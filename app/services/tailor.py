"""Tailor a resume to a job description.

Two engines produce the same shape:
  - "ai": an LLM rewords the summary and bullets, then `enforce_facts` strips anything it made up.
  - "rules": no AI. Skills and bullets are reordered so the most job-relevant come first. Nothing is reworded.

The rules engine is the fallback whenever no AI provider is configured or the provider fails, so tailoring
always returns something truthful.
"""
from __future__ import annotations

import json
import re

import httpx

from app.config import Settings
from app.models import ExperienceItem, Resume
from app.services import llm, prompts
from app.services.keywords import CATEGORIES, check_resume, count_term
from app.services.resume_parse import parse_resume, resume_to_text

_NUMBER = re.compile(r"\$?\d[\d,]*(?:\.\d+)?(?:%|[kKmMbB]\b|x\b)?")
_SENIOR = re.compile(r"\b(senior|staff|principal|lead|head|director|manager|architect|vp)\b", re.IGNORECASE)
_ENTRY = re.compile(r"\b(intern|internship|graduate|entry[- ]level|junior|trainee|fresher|new grad)\b", re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def infer_level(resume: Resume, job_description: str) -> str:
    """Pick the prompt strategy from the job posting first, then from the resume's most recent title."""
    head = job_description[:400]
    if _SENIOR.search(head):
        return "senior"
    if _ENTRY.search(head):
        return "entry"
    latest = resume.experience[0].role if resume.experience else ""
    if _SENIOR.search(latest):
        return "senior"
    if not resume.experience or _ENTRY.search(latest):
        return "entry"
    return "mid"


# Categories that name concrete skills and tools. Claiming one of these is a factual claim about the candidate.
# Soft skills and plain repeated words are left out: echoing the job's wording there is the point of tailoring.
_HARD_SKILLS = {entry[0]: entry for name, entries in CATEGORIES.items() if name != "Soft skills" for entry in entries}
_ALL_GROUPS = {entry[0]: entry for entries in CATEGORIES.values() for entry in entries}


def _job_terms(resume_text: str, job_description: str) -> tuple[list[list[str]], list[list[str]]]:
    """Keyword groups the job asks for: (those the resume has, hard skills the resume lacks)."""
    result = check_resume(resume_text, job_description)
    have = [_ALL_GROUPS.get(label, [label]) for label in result["matched"]]
    lack = [_HARD_SKILLS[label] for label in result["missing"] if label in _HARD_SKILLS]
    return have, lack


def _hits(text: str, groups: list[list[str]]) -> int:
    low = text.lower()
    return sum(1 for variants in groups if any(count_term(low, v) for v in variants))


def tailor_with_rules(resume: Resume, resume_text: str, job_description: str) -> Resume:
    """Reorder only. Stable sorts keep the original order among equally relevant items."""
    have, _ = _job_terms(resume_text, job_description)
    out = resume.model_copy(deep=True)
    out.skills = sorted(out.skills, key=lambda s: -_hits(s, have))
    for item in out.experience:
        item.bullets = sorted(item.bullets, key=lambda b: -_hits(b, have))
    return out


def _overlap(a: str, b: str) -> float:
    """Share of words two bullets have in common (0 to 1), ignoring very short words."""
    wa = {w for w in _key(a).split() if len(w) > 3}
    wb = {w for w in _key(b).split() if len(w) > 3}
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def _numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", "").lower() for m in _NUMBER.finditer(text)}


def enforce_facts(candidate: Resume, original: Resume, resume_text: str, job_description: str) -> tuple[Resume, list[str]]:
    """Make an AI-written resume safe: everything in the result must trace back to the candidate's own resume.

    Identity, contact, education and extra sections always come from the original. Experience entries must match
    an original company. Skills, numbers and job keywords the resume never mentioned are removed. Anything the AI
    dropped is put back. Returns the cleaned resume and a list of what was changed.
    """
    warnings: list[str] = []
    source_numbers = _numbers(resume_text)
    _, lacking = _job_terms(resume_text, job_description)

    def invented(text: str) -> str | None:
        """Why this text is not allowed, or None when it is fine."""
        extra = _numbers(text) - source_numbers
        if extra:
            return f"a number not in your resume ({sorted(extra)[0]})"
        low = text.lower()
        for variants in lacking:
            if any(count_term(low, v) for v in variants):
                return f'"{variants[0]}", which your resume does not mention'
        return None

    out = original.model_copy(deep=True)

    # Summary: use the rewrite unless it claims something new.
    summary = candidate.summary.strip()
    if summary:
        reason = invented(summary)
        if reason:
            warnings.append(f"Kept your original summary because the rewrite added {reason}.")
        else:
            out.summary = summary

    # Skills: the AI's order, limited to skills the resume has, then any it left out.
    originals = {_key(s): s for s in original.skills}
    ordered: list[str] = []
    for skill in candidate.skills:
        k = _key(skill)
        if k in originals and originals[k] not in ordered:
            ordered.append(originals[k])
        elif k not in originals and skill.strip():
            warnings.append(f'Removed the skill "{skill.strip()}" because it is not in your resume.')
    out.skills = ordered + [s for s in original.skills if s not in ordered]

    # Experience: match each rewritten entry to an original by company (then role), keep the original header.
    unmatched = list(range(len(original.experience)))  # indexes, so identical-looking entries stay distinct
    rebuilt: dict[int, ExperienceItem] = {}
    for entry in candidate.experience:
        same_company = [i for i in unmatched if _key(original.experience[i].company) and _key(original.experience[i].company) == _key(entry.company)]
        # Two stints at one company: prefer the one whose title also matches.
        index = next((i for i in same_company if _key(original.experience[i].role) == _key(entry.role)), same_company[0] if same_company else None)
        if index is None:
            index = next((i for i in unmatched if not _key(original.experience[i].company) and _key(original.experience[i].role) and _key(original.experience[i].role) == _key(entry.role)), None)
        match = original.experience[index] if index is not None else None
        if match is None:
            label = ", ".join(p for p in (entry.role, entry.company) if p) or "an entry"
            warnings.append(f"Removed {label} because it is not in your resume.")
            continue
        unmatched.remove(index)
        bullets: list[str] = []
        dropped = False
        for bullet in entry.bullets:
            bullet = " ".join(bullet.split())
            if not bullet:
                continue
            reason = invented(bullet)
            if reason:
                warnings.append(f"Dropped a rewritten bullet at {match.company or match.role} because it added {reason}.")
                dropped = True
            else:
                bullets.append(bullet)
        # Never end up with fewer facts than the original: fall back to the original bullets when too many were lost.
        if len(bullets) < max(1, len(match.bullets) // 2):
            if match.bullets:
                warnings.append(f"Kept your original bullets at {match.company or match.role}.")
            bullets = list(match.bullets)
        elif dropped:
            # A dropped rewrite must not cost the candidate a real achievement: put back originals nothing else covers.
            bullets += [b for b in match.bullets if not any(_overlap(b, kept) >= 0.4 for kept in bullets)]
        rebuilt[index] = ExperienceItem(role=match.role, company=match.company, period=match.period, bullets=bullets)

    # Keep the original order of jobs, and restore any the AI left out.
    out.experience = [rebuilt.get(i, o) for i, o in enumerate(original.experience)]
    if unmatched and candidate.experience:
        warnings.append("Restored experience entries the rewrite left out.")

    return out, warnings


async def tailor(settings: Settings, resume_text: str, job_description: str, level: str | None = None, client: httpx.AsyncClient | None = None) -> dict:
    """Returns {resume, match_score, matched_keywords, missing_keywords, engine, warnings}."""
    original = parse_resume(resume_text)
    warnings: list[str] = []
    engine = "rules"
    result = tailor_with_rules(original, resume_text, job_description)

    # The AI needs structure to reword. Without recognisable experience there is nothing safe to rewrite.
    if settings.llm_configured and original.experience:
        try:
            data = await llm.complete_json(
                settings,
                prompts.system_prompt(level or infer_level(original, job_description)),
                prompts.user_prompt(json.dumps(original.model_dump(), indent=1), resume_text, job_description),
                client=client,
            )
            candidate = Resume.model_validate({k: data.get(k) for k in ("summary", "skills", "experience") if data.get(k) is not None})
            cleaned, warnings = enforce_facts(candidate, original, resume_text, job_description)
            # Reorder what the guard restored, so restored originals still lead with the relevant items.
            result = tailor_with_rules(cleaned, resume_text, job_description) if warnings else cleaned
            engine = "ai"
        except llm.LLMError as e:
            warnings = [f"{e} Your resume was reordered for this job instead of rewritten."]
        except ValueError:
            warnings = ["The AI response could not be used. Your resume was reordered for this job instead of rewritten."]
    elif not settings.llm_configured:
        warnings = ["AI rewriting is not set up yet, so your resume was reordered for this job, not reworded."]
    else:
        warnings = ["We could not find an Experience section to rewrite, so your resume was kept as written."]

    score = check_resume(resume_to_text(result), job_description)
    return {
        "resume": result,
        "match_score": score["score"],
        "matched_keywords": score["matched"],
        "missing_keywords": score["missing"],
        "engine": engine,
        "warnings": warnings,
    }
