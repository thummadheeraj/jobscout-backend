"""Keyword matching between a resume and a job description.

A line-for-line port of the browser checker (src/components/ats/keywords.js in jobscout-frontend), so the score a
signed-in user sees after tailoring agrees with the free ATS check. No AI involved.
"""
from __future__ import annotations

import re
from datetime import datetime

# Each entry lists spellings that count as the same keyword (acronym + full term). The first is the label.
CATEGORIES: dict[str, list[list[str]]] = {
    "Languages": [
        ["python"], ["javascript", "js"], ["typescript", "ts"], ["java"], ["c++"], ["c#"], ["go", "golang"], ["rust"], ["ruby"], ["php"],
        ["swift"], ["kotlin"], ["scala"], ["sql"], ["bash", "shell"], ["r"], ["html"], ["css"],
    ],
    "Frameworks": [
        ["react", "reactjs"], ["next.js", "nextjs"], ["node.js", "nodejs", "node"], ["express"], ["django"], ["flask"], ["fastapi"],
        ["spring", "spring boot"], ["angular"], ["vue", "vue.js"], [".net", "dotnet"], ["rails", "ruby on rails"], ["tailwind", "tailwind css"], ["graphql"],
    ],
    "Cloud & DevOps": [
        ["aws", "amazon web services"], ["azure"], ["gcp", "google cloud"], ["docker"], ["kubernetes", "k8s"], ["terraform"],
        ["ci/cd", "continuous integration", "continuous delivery"], ["jenkins"], ["github actions"], ["linux"], ["git"], ["ansible"], ["monitoring"], ["serverless"],
    ],
    "Databases": [
        ["postgresql", "postgres"], ["mysql"], ["mongodb", "mongo"], ["redis"], ["dynamodb"], ["elasticsearch"], ["snowflake"], ["bigquery"],
        ["kafka"], ["spark"], ["airflow"], ["data warehouse", "data warehousing"], ["etl"], ["nosql"],
    ],
    "AI & Data": [
        ["machine learning", "ml"], ["deep learning"], ["nlp", "natural language processing"], ["pytorch"], ["tensorflow"], ["scikit-learn", "sklearn"],
        ["llm", "large language models", "large language model"], ["generative ai", "genai"], ["computer vision"], ["data analysis", "data analytics"],
        ["statistics", "statistical"], ["a/b testing", "ab testing"], ["pandas"], ["tableau"], ["power bi"],
    ],
    "APIs & Architecture": [
        ["rest", "restful", "rest api", "rest apis"], ["api", "apis"], ["microservices", "microservice"], ["system design"], ["distributed systems"],
        ["scalability", "scalable"], ["testing", "unit testing"], ["agile", "scrum"], ["code review", "code reviews"], ["oauth"], ["security"], ["performance optimization"],
    ],
    "Soft skills": [
        ["communication", "communicate"], ["collaboration", "collaborate", "cross-functional"], ["leadership", "lead", "led", "leading"],
        ["mentoring", "mentor", "mentored"], ["problem solving", "problem-solving"], ["ownership"], ["stakeholders", "stakeholder"],
        ["project management"], ["time management"], ["adaptability"], ["analytical"],
    ],
}

STOP = set(
    """a about above across after again all also am an and any are as at be because been before being between both but by can could did do does doing down during each few for from further had has have having he her here hers him his how i if in into is it its just may me more most must my no nor not now of off on once only or other our out over own same she should so some such than that the their them then there these they this those through to too under until up us very was we were what when where which while who whom why will with would you your
    ability able apply applicant applicants candidate candidates company role roles job jobs work working team teams looking join including include includes etc plus new strong years year experience experienced responsibilities requirements required preferred ideal opportunity benefits position need needs want wants like using use used building build help helps across within ensure ensuring best great good well high low part full time day days week make makes making get getting take takes way ways every per across seeking""".split()
)

_WORD = re.compile(r"[a-z][a-z0-9+#-]{2,}")


def _norm(text: str) -> str:
    return text.lower().replace("‘", "'").replace("’", "'")


def _round(x: float) -> int:
    """Round half up, like JavaScript's Math.round (Python's round() rounds half to even)."""
    return int(x + 0.5)


def count_term(text: str, term: str) -> int:
    """Whole-term matches: not glued to other letters or digits, so "java" does not match "javascript"."""
    pattern = rf"(?<![a-z0-9+#.]){re.escape(term)}(?![a-z0-9+#]|\.[a-z0-9])"
    return len(re.findall(pattern, text))


def _count_any(text: str, variants: list[str]) -> int:
    return sum(count_term(text, v) for v in variants)


# ── Years of experience (same rules as checkExperience in the browser checker) ──
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_YEARS = re.compile(r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\b")
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_POINT = r"(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+|(\d{1,2})/)?((?:19|20)\d{2})"
_RANGE = re.compile(rf"{_POINT}\s*(?:-|–|—|to)\s*(?:{_POINT}|(present|current|now|ongoing))")
_EXPERIENCE_HEADING = re.compile(r"^\s*(?:work |professional |relevant )?(?:experience|employment(?: history)?|work history)\s*:?\s*$", re.MULTILINE)
_SECTION_END = re.compile(r"^\s*(education|projects?|skills|technical skills|certifications?|awards|publications|languages|interests|references|summary|profile)\s*:?\s*$", re.MULTILINE)
_ABOUT_WORK = re.compile(r"experience|\bexp\b|background|working|\bwork\b|professional|industry")
_MINIMUM = re.compile(r"minimum|at least|\bmin\b")
_SENTENCE_BREAK = re.compile(r"[.!?;\n]")


def _year_mentions(text: str) -> list[int]:
    """"N years" mentions that are about work experience. "3-5 years" counts as 3.

    A mention counts when words like "experience" follow it or "minimum" precedes it, within the same sentence,
    so "10 years in business" is ignored. If none qualify, every mention is returned instead of nothing.
    """
    every: list[int] = []
    about_work: list[int] = []
    for m in _YEARS.finditer(text):
        n = _NUM_WORDS.get(m.group(1)) or int(m.group(1))
        if not 0 < n <= 40:
            continue
        every.append(n)
        after = _SENTENCE_BREAK.split(text[m.end() : m.end() + 60])[0]
        before = _SENTENCE_BREAK.split(text[max(0, m.start() - 30) : m.start()])[-1]
        if _ABOUT_WORK.search(after) or _MINIMUM.search(before):
            about_work.append(n)
    return about_work or every


def _years_from_dates(text: str, now: datetime) -> float | None:
    """Years covered by the date ranges in the Experience section, without double counting overlapping jobs."""
    heading = _EXPERIENCE_HEADING.search(text)
    if not heading:
        return None
    section = re.sub(r"^.*\n", "", text[heading.start() :], count=1)
    end = _SECTION_END.search(section)
    if end:
        section = section[: end.start()]

    now_months = now.year * 12 + now.month - 1
    spans: list[tuple[int, int]] = []
    for m in _RANGE.finditer(section):
        start = int(m.group(3)) * 12 + (_MONTHS[m.group(1)] if m.group(1) else min(11, int(m.group(2)) - 1) if m.group(2) else 0)
        if m.group(7):
            stop = now_months
        else:
            # An end with no month counts through December.
            stop = int(m.group(6)) * 12 + (_MONTHS[m.group(4)] if m.group(4) else min(11, int(m.group(5)) - 1) if m.group(5) else 11)
        if stop >= start and start <= now_months:
            spans.append((start, min(stop, now_months)))
    if not spans:
        return None
    spans.sort()
    months = 0
    cur_from, cur_to = spans[0]
    for start, stop in spans[1:]:
        if start <= cur_to + 1:
            cur_to = max(cur_to, stop)
        else:
            months += cur_to - cur_from + 1
            cur_from, cur_to = start, stop
    months += cur_to - cur_from + 1
    return _round(months / 12 * 10) / 10


def check_experience(resume: str, job: str, now: datetime | None = None) -> dict | None:
    """Does the job ask for a number of years, and does the resume show that many?

    None when the job states no requirement, else {required, found, meets}. `found` is the larger of what the
    resume says and what its job dates add up to; it is None, and so is `meets`, when the resume gives neither.
    """
    asked = _year_mentions(_norm(job))
    if not asked:
        return None
    required = max(asked)
    r = _norm(resume)
    dated = _years_from_dates(r, now or datetime.now())
    candidates: list[float] = [*_year_mentions(r), *([] if dated is None else [dated])]
    found = max(candidates) if candidates else None
    if found is not None and float(found).is_integer():
        found = int(found)
    return {"required": required, "found": found, "meets": None if found is None else found >= required}


def check_resume(resume: str, job: str) -> dict:
    """Returns {score, categories: [{name, matched, total, pct}], matched, missing, total, experience}."""
    r, j = _norm(resume), _norm(job)
    found: list[dict] = []
    used: set[str] = set()

    for category, entries in CATEGORIES.items():
        for variants in entries:
            n = _count_any(j, variants)
            if not n:
                continue
            used.update(variants)
            found.append({"category": category, "label": variants[0], "n": n, "hit": _count_any(r, variants) > 0})

    # Frequent plain words that are not in the dictionaries, so unusual skills still count.
    freq: dict[str, int] = {}
    for w in _WORD.findall(j):
        if w not in STOP and w not in used:
            freq[w] = freq.get(w, 0) + 1
    extra = sorted(((w, n) for w, n in freq.items() if n >= 2), key=lambda kv: -kv[1])[:8]
    for w, n in extra:
        found.append({"category": "Other", "label": w, "n": n, "hit": count_term(r, w) > 0})

    by_cat: dict[str, dict] = {}
    hit = total_weight = 0
    for k in found:
        w = min(k["n"], 3)
        total_weight += w
        c = by_cat.setdefault(k["category"], {"name": k["category"], "matched": 0, "total": 0, "w": 0, "w_hit": 0})
        c["total"] += 1
        c["w"] += w
        if k["hit"]:
            hit += w
            c["matched"] += 1
            c["w_hit"] += w

    return {
        "score": _round(hit / total_weight * 100) if total_weight else 0,
        "categories": [{"name": c["name"], "matched": c["matched"], "total": c["total"], "pct": _round(c["w_hit"] / c["w"] * 100)} for c in by_cat.values()],
        "matched": [k["label"] for k in found if k["hit"]],
        "missing": [k["label"] for k in sorted((k for k in found if not k["hit"]), key=lambda k: -k["n"])],
        "total": len(found),
        "experience": check_experience(resume, job),
    }
