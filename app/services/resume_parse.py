"""Turn pasted resume text into a structured Resume, with plain rules (no AI).

Resumes are messy, so this aims to be safe rather than clever: anything it cannot place is kept verbatim in an
extra section instead of being dropped.
"""
from __future__ import annotations

import re

from app.models import ExperienceItem, ExtraSection, Resume

HEADINGS: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "professional summary", "profile", "objective", "career objective", "about", "about me"),
    "skills": ("skills", "technical skills", "core skills", "key skills", "skills & tools", "technologies", "core competencies", "competencies"),
    "experience": ("experience", "work experience", "professional experience", "employment", "employment history", "work history", "relevant experience"),
    "education": ("education", "education & certifications", "academic background", "academics"),
}
OTHER_HEADINGS = (
    "projects", "personal projects", "academic projects", "certifications", "certificates", "licenses", "awards", "honors",
    "publications", "volunteering", "volunteer experience", "languages", "interests", "achievements", "courses", "coursework", "references",
)

_BULLET = re.compile(r"^\s*(?:[-*\x7f•●○■▪◦‣➢→✓·–—]|\d{1,2}[.)])\s+")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_POINT = rf"(?:{_MONTH}\s+\d{{4}}|\d{{1,2}}/\d{{4}}|\d{{4}})"
_PERIOD = re.compile(
    rf"\(?\b({_POINT}\s*(?:-|–|—|to)\s*(?:{_POINT}|present|current|now|ongoing)|(?:summer|winter|spring|fall|autumn)\s+\d{{4}}|{_MONTH}\s+\d{{4}}|\d{{4}})\b\)?",
    re.IGNORECASE,
)
_CONTACT = re.compile(r"@|linkedin|github|https?://|www\.|\+?\d[\d\s().-]{7,}\d", re.IGNORECASE)


def _heading(line: str) -> tuple[str, str] | None:
    """Returns (kind, title) when the line is a section heading. kind is one of HEADINGS, or "other"."""
    text = line.strip().rstrip(":").strip()
    if not text or len(text) > 40 or _BULLET.match(line):
        return None
    key = re.sub(r"\s+", " ", text.lower())
    for kind, names in HEADINGS.items():
        if key in names:
            return kind, text
    if key in OTHER_HEADINGS:
        return "other", text
    return None


def _clean_bullet(line: str) -> str:
    return _BULLET.sub("", line).strip()


def _split_skills(lines: list[str]) -> list[str]:
    skills: list[str] = []
    seen: set[str] = set()
    for line in lines:
        line = _clean_bullet(line)
        # "Languages: Python, Go" keeps only what follows the label.
        if ":" in line and len(line.split(":", 1)[0]) <= 30:
            line = line.split(":", 1)[1]
        for part in re.split(r"[,;|•·]|\s{3,}", line):
            skill = part.strip(" .")
            if skill and len(skill) <= 60 and skill.lower() not in seen:
                seen.add(skill.lower())
                skills.append(skill)
    return skills


_ROLE_WORDS = re.compile(
    r"\b(engineer|developer|programmer|manager|analyst|intern|designer|scientist|lead|director|consultant|specialist|architect|associate|"
    r"officer|administrator|coordinator|assistant|head|vp|president|founder|technician|representative|executive|accountant|recruiter|"
    r"writer|editor|teacher|professor|researcher|nurse|advisor|strategist|marketer|supervisor|trainee|apprentice|tester|operator)\b",
    re.IGNORECASE,
)


def _looks_like_role(text: str) -> bool:
    return bool(_ROLE_WORDS.search(text))


def _split_header(text: str) -> tuple[str, str]:
    """Best-effort split of "Role, Company" / "Role at Company" / "Role | Company" / "Role - Company"."""
    text = text.strip(" ,|-–—·")
    for sep in (r"\s+at\s+", r"\s+@\s+", r"\s*\|\s*", r"\s+[–—-]\s+", r"\s*·\s*", r",\s*"):
        parts = re.split(sep, text, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            first, second = parts[0].strip(), parts[1].strip(" ,")
            # "Acme Corp - Senior Engineer": the part that reads like a job title is the role.
            if _looks_like_role(second) and not _looks_like_role(first):
                return second, first
            return first, second
    return text, ""


def _parse_experience(lines: list[str]) -> list[ExperienceItem]:
    items: list[ExperienceItem] = []
    current: ExperienceItem | None = None
    for raw in lines:
        if not raw.strip():
            continue
        if _BULLET.match(raw):
            if current is None:
                current = ExperienceItem()
                items.append(current)
            current.bullets.append(_clean_bullet(raw))
            continue

        line = raw.strip()
        match = _PERIOD.search(line)
        period = match.group(1).strip() if match else ""
        rest = (line[: match.start()] + line[match.end() :]).strip() if match else line
        role, company = _split_header(rest) if rest else ("", "")

        # A second header line straight after the first (company on one line, role on the next) fills the gaps.
        if current is not None and not current.bullets and (not current.company or not current.period or not current.role):
            if period and not current.period:
                current.period = period
            if role and company:
                current.role = current.role or role
                current.company = current.company or company
            elif role:
                if current.role and not current.company:
                    # Two single-part lines: decide which one is the job title.
                    if _looks_like_role(role) and not _looks_like_role(current.role):
                        current.company, current.role = current.role, role
                    else:
                        current.company = role
                elif not current.role:
                    current.role = role
            continue

        # A wrapped line continuing the previous bullet, not a new job.
        if current is not None and current.bullets and not period and (line[:1].islower() or len(line.split()) > 12):
            current.bullets[-1] = f"{current.bullets[-1]} {line}"
            continue

        current = ExperienceItem(role=role, company=company, period=period)
        items.append(current)
    return [i for i in items if i.role or i.company or i.bullets]


def parse_resume(text: str) -> Resume:
    lines = [l.rstrip() for l in text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ").split("\n")]

    # Everything before the first heading is the header block: name, then contact details.
    first_heading = next((i for i, l in enumerate(lines) if _heading(l)), len(lines))
    header = [l.strip() for l in lines[:first_heading] if l.strip()]
    name, contact_parts, lead = "", [], []
    for i, line in enumerate(header):
        if i == 0 and not _CONTACT.search(line) and len(line.split()) <= 6:
            name = line
        elif _CONTACT.search(line) or (i <= 2 and len(line) <= 80 and not line.endswith(".")):
            contact_parts.append(line)
        else:
            lead.append(line)

    sections: dict[str, list[str]] = {k: [] for k in HEADINGS}
    extras: list[ExtraSection] = []
    kind: str | None = None
    for line in lines[first_heading:]:
        found = _heading(line)
        if found:
            kind = found[0]
            if kind == "other":
                extras.append(ExtraSection(title=found[1]))
            continue
        if kind == "other":
            if line.strip():
                extras[-1].lines.append(_clean_bullet(line))
        elif kind:
            sections[kind].append(line)

    summary = " ".join(l.strip() for l in sections["summary"] if l.strip()) or " ".join(lead)
    resume = Resume(
        name=name,
        contact="  |  ".join(contact_parts),
        summary=summary,
        skills=_split_skills(sections["skills"]),
        experience=_parse_experience(sections["experience"]),
        education=[_clean_bullet(l) for l in sections["education"] if l.strip()],
        sections=[e for e in extras if e.lines],
    )

    # No recognisable headings at all: keep the text rather than return an empty resume.
    if not (resume.skills or resume.experience or resume.education or resume.sections):
        body = [l.strip() for l in lines if l.strip() and l.strip() != name and l.strip() not in contact_parts]
        resume.summary = ""
        resume.sections = [ExtraSection(title="Resume", lines=body)]
    return resume


def resume_to_text(r: Resume) -> str:
    """Plain-text rendering, in the same order the frontend uses for "Copy text"."""
    out: list[str] = [x for x in (r.name, r.contact) if x]
    if r.summary:
        out += ["", "SUMMARY", r.summary]
    if r.skills:
        out += ["", "SKILLS", ", ".join(r.skills)]
    if r.experience:
        out += ["", "EXPERIENCE"]
        for x in r.experience:
            head = ", ".join(p for p in (x.role, x.company) if p)
            out.append(f"{head} ({x.period})" if x.period else head)
            out += [f"- {b}" for b in x.bullets]
            out.append("")
    if r.education:
        out += ["EDUCATION", *r.education]
    for s in r.sections:
        out += ["", s.title.upper(), *s.lines]
    return "\n".join(out).strip()
