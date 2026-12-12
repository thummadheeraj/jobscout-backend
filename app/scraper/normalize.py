"""Field inference and text clean-up for scraped jobs. Port of normalize.ts."""
from __future__ import annotations

import re

from .jscompat import js_regex, js_trim, ms_to_iso, now_iso, now_ms, parse_date_ms

# Regex patterns for job type detection (order: most specific first)
TYPE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("part-time", js_regex(r"\b(?:part[-\s]?time|pt)\b", "i")),
    ("contract", js_regex(r"\b(?:contract|freelance|temporary)\b", "i")),
    ("internship", js_regex(r"\b(?:intern|internship|co-?op)\b", "i")),
    ("remote", js_regex(r"\b(?:remote|work from home|wfh|distributed)\b", "i")),
    ("full-time", js_regex(r"\b(?:full[-\s]?time|permanent)\b", "i")),
]

# Regex patterns for experience level (order: most specific first)
LEVEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("executive", js_regex(r"\b(?:vp|vice president|cto|ceo|cfo|coo|chief)\b", "i")),
    ("lead", js_regex(r"\b(?:lead|manager|head of|director)\b", "i")),
    ("senior", js_regex(r"\b(?:senior|sr\.?|staff|principal)\b", "i")),
    ("entry", js_regex(r"\b(?:entry[- ]?level|junior|jr\.?|new grad|graduate)\b", "i")),
]


def infer_job_type(text: str | None) -> str:
    """First matching job type, defaulting to 'full-time'."""
    if not text:
        return "full-time"
    for job_type, pattern in TYPE_PATTERNS:
        if pattern.search(text):
            return job_type
    return "full-time"


def infer_experience_level(text: str | None) -> str:
    """First matching experience level, defaulting to 'mid'."""
    if not text:
        return "mid"
    for level, pattern in LEVEL_PATTERNS:
        if pattern.search(text):
            return level
    return "mid"


# Salary ranges like "$120k - $180k", "$120,000 - $180,000", "$120K–$180K".
# Requires $ sign on the first number to avoid matching "3 to 5 years".
_SALARY_RANGE = js_regex(r"\$([\d,]+)\s*[kK]?\s*[-–—]\s*\$?([\d,]+)\s*[kK]?")
# Single value like "$150k" (requires $ prefix and a k suffix)
_SALARY_SINGLE = js_regex(r"\$([\d,]+)\s*[kK]")


def _parse_int(digits: str) -> int | None:
    """parseInt(digits.replace(/,/g, ''), 10); None stands for NaN (the capture was only commas)."""
    cleaned = digits.replace(",", "")
    return int(cleaned) if cleaned else None


def parse_salary(text: str | None) -> dict[str, int | None]:
    """Extract a yearly salary range from free text as {'min', 'max'}; both None when nothing usable is found."""
    if not text:
        return {"min": None, "max": None}

    range_match = _SALARY_RANGE.search(text)
    if range_match:
        low = _parse_int(range_match.group(1))
        high = _parse_int(range_match.group(2))
        if low is not None and high is not None:  # a NaN fails every comparison in the TS
            if low < 1000:
                low *= 1000
            if high < 1000:
                high *= 1000
            # Sanity check: salary should be between $10k and $1M
            if low >= 10000 and high >= 10000 and high <= 1000000:
                return {"min": low, "max": high}

    single_match = _SALARY_SINGLE.search(text)
    if single_match:
        val = _parse_int(single_match.group(1))
        if val is not None:
            if val < 1000:
                val *= 1000
            if 10000 <= val <= 1000000:
                return {"min": val, "max": val}

    return {"min": None, "max": None}


TECH_KEYWORDS = [
    "React", "TypeScript", "JavaScript", "Python", "Java", "Go", "Rust",
    "Node.js", "Next.js", "Vue", "Angular", "Django", "Rails", "Spring",
    "AWS", "GCP", "Azure", "Docker", "Kubernetes", "Terraform",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "GraphQL", "REST",
    "Machine Learning", "AI", "Data Science", "DevOps", "SRE",
    "iOS", "Android", "React Native", "Flutter", "Swift", "Kotlin",
    "C++", "C#", ".NET", "PHP", "Ruby", "Scala", "Elixir",
    "Figma", "Design", "Product", "Marketing", "Sales", "Finance",
]


def extract_tags(title: str | None, description: str | None) -> list[str]:
    """Up to 10 keywords found (as case-insensitive substrings) in the title or description, in list order."""
    combined = f"{title or ''} {description or ''}".lower()
    found = [keyword for keyword in TECH_KEYWORDS if keyword.lower() in combined]
    return found[:10]


_WHITESPACE_RUN = js_regex(r"\s+")


def clean_text(text: str | None) -> str:
    """Collapse whitespace runs to single spaces and trim."""
    if not text:
        return ""
    return js_trim(_WHITESPACE_RUN.sub(" ", text))


# (pattern, replacement) pairs, applied in order; every TS pattern here has the `g` flag.
_ENTITY_TAG_DECODE: list[tuple[re.Pattern[str], str]] = [
    (js_regex(r"&lt;", "i"), "<"),
    (js_regex(r"&gt;", "i"), ">"),
    (js_regex(r"&amp;", "i"), "&"),
    (js_regex(r"&quot;", "i"), '"'),
    (js_regex(r"&#39;", "i"), "'"),
]

_HTML_STRIP: list[tuple[re.Pattern[str], str]] = [
    (js_regex(r"<br\s*\/?>", "i"), "\n"),
    # Convert <li> to bullet points for readable plain text
    (js_regex(r"<li[^>]*>", "i"), "\n• "),
    (js_regex(r"<\/(?:p|div|h[1-6]|li|tr|blockquote|section|article|header|footer)>", "i"), "\n"),
    (js_regex(r"<(?:p|div|h[1-6]|ul|ol|tr|blockquote|section|article|header|footer)[^>]*>", "i"), "\n"),
    (js_regex(r"<[^>]*>"), " "),
    (js_regex(r"&nbsp;", "i"), " "),
    (js_regex(r"&#xa0;", "i"), " "),
    (js_regex(r"&#x200b;", "i"), ""),
    (js_regex(r"&#x[0-9a-f]+;", "i"), " "),
    (js_regex(r"&#\d+;"), " "),
    (js_regex(r"&amp;", "i"), "&"),
    (js_regex(r"&lt;", "i"), "<"),
    (js_regex(r"&gt;", "i"), ">"),
    (js_regex(r"&quot;", "i"), '"'),
    (js_regex(r"&#39;", "i"), "'"),
    (js_regex(r"[ \t]+"), " "),
    (js_regex(r"\n[ \t]+"), "\n"),
    (js_regex(r"[ \t]+\n"), "\n"),
    (js_regex(r"\n{3,}"), "\n\n"),
]


def html_to_text(html: str | None) -> str:
    """Strip HTML preserving paragraph structure (block tags become newlines)."""
    if not html:
        return ""
    # First pass: decode HTML entities that may form tags (handles double-encoded
    # content like Greenhouse, which returns &lt;p&gt; instead of <p>)
    text = html
    for pattern, replacement in _ENTITY_TAG_DECODE:
        text = pattern.sub(replacement, text)
    # Now strip actual HTML tags
    for pattern, replacement in _HTML_STRIP:
        text = pattern.sub(replacement, text)
    return js_trim(text)


def sanitize_date(date_str: str | None) -> str:
    """The date as an ISO string if it parses, otherwise now (so the job ages out after max_job_age_days)."""
    if not date_str:
        return now_iso()
    parsed = parse_date_ms(date_str)
    if parsed is None:
        return now_iso()
    return ms_to_iso(parsed)


def is_job_fresh(posted_at: str, max_age_days: float) -> bool:
    """True if the job date is within max_age_days from now."""
    posted = parse_date_ms(posted_at)
    if posted is None:
        return True  # keep jobs with unparseable dates (sanitize_date will store now)
    cutoff = now_ms() - max_age_days * 24 * 60 * 60 * 1000
    return posted >= cutoff
