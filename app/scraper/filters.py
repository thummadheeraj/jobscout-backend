"""Location (US/Canada) and technical-role filters. Port of filters.ts."""
from __future__ import annotations

import re

from .jscompat import js_regex, js_trim
from .types import NormalizedJob
from .utils import log

# ──────────── Location filter: US & Canada only ────────────

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
}

US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california",
    "colorado", "connecticut", "delaware", "florida", "georgia",
    "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri",
    "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina",
    "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia",
}

CA_PROVINCES = {
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
}

CA_PROVINCE_NAMES = {
    "alberta", "british columbia", "manitoba", "new brunswick",
    "newfoundland", "newfoundland and labrador", "nova scotia",
    "northwest territories", "nunavut", "ontario",
    "prince edward island", "quebec", "saskatchewan", "yukon",
}

# Major US/CA tech hubs that often appear without state/province
US_CA_CITIES = {
    "new york city", "nyc", "manhattan", "brooklyn",
    "san francisco", "sf bay area", "bay area", "silicon valley",
    "los angeles", "chicago", "houston", "phoenix", "philadelphia",
    "san diego", "dallas", "san jose", "austin", "seattle",
    "denver", "boston", "nashville", "detroit", "portland",
    "atlanta", "miami", "tampa", "pittsburgh", "minneapolis",
    "salt lake city", "raleigh", "charlotte", "las vegas",
    "washington dc", "washington d.c.",
    # Canada
    "toronto", "greater toronto area", "gta",
    "montreal", "vancouver", "calgary", "edmonton",
    "ottawa", "winnipeg", "waterloo", "kitchener",
}

COUNTRY_US = js_regex(r"\bunited\s+states\b|\busa\b|\bu\.s\.a\b|\bu\.s\b", "i")
COUNTRY_CA = js_regex(r"\bcanada\b", "i")

# Locations we can't geo-filter: include by default
PASSTHROUGH = js_regex(r"^(?:remote|hybrid|flexible|anywhere|multiple|various|not specified|tbd)", "i")

_LOCATION_SPLIT = js_regex(r"[,;|]")


def is_us_or_canada(location: str) -> bool:
    """True if the location looks like the US or Canada, or cannot be geo-filtered at all."""
    if not location:
        return True
    loc = js_trim(location)

    if PASSTHROUGH.search(loc):
        return True
    if COUNTRY_US.search(loc) or COUNTRY_CA.search(loc):
        return True

    for part in (js_trim(p) for p in _LOCATION_SPLIT.split(loc)):
        upper = part.upper()
        lower = part.lower()

        if upper == "US" or upper == "USA":
            return True
        if upper in US_STATES:
            return True
        if upper in CA_PROVINCES:
            return True
        if lower in US_STATE_NAMES:
            return True
        if lower in CA_PROVINCE_NAMES:
            return True
        if lower in US_CA_CITIES:
            return True

    return False


# ──────────── Technical role filter ────────────

TECH_PATTERNS: list[re.Pattern[str]] = [
    js_regex(p, "i")
    for p in [
        # Core engineering
        r"engineer",
        r"developer",
        r"programmer",
        r"\bsoftware\b",
        r"\bfirmware\b",
        r"\bhardware\b",
        r"\bembedded\b",
        r"\barchitect\b",

        # Stack / specialization
        r"\bfull[-\s]?stack\b",
        r"\bfront[-\s]?end\b",
        r"\bback[-\s]?end\b",
        r"\bdevops\b",
        r"\bsre\b",
        r"\bsite\s+reliability\b",

        # Data & AI/ML
        r"\bdata\s+(?:scientist|engineer|analyst|architect|platform)",
        r"\bmachine\s+learning\b",
        r"\bdeep\s+learning\b",
        r"\bcomputer\s+vision\b",
        r"\bnlp\b",
        r"\b(?:ai|ml)\s+(?:engineer|scientist|research|lead|manager|ops)",

        # QA & Testing
        r"\bqa\b",
        r"\bsdet\b",
        r"\bquality\s+(?:assurance|engineer)",
        r"\btest(?:ing)?\s+(?:engineer|autom|lead)",

        # Mobile
        r"\bios\b",
        r"\bandroid\b",
        r"\bmobile\s+(?:engineer|developer)",

        # Infra / Cloud / Security
        r"\binfrastructure\b",
        r"\bcloud\s+(?:engineer|architect|ops)",
        r"\bplatform\s+(?:engineer|architect)",
        r"\bsecurity\s+(?:engineer|analyst|architect|researcher)",
        r"\bcyber\s*security\b",
        r"\binfo\s*sec\b",
        r"\bnetwork\s+engineer",
        r"\bsystems?\s+(?:engineer|admin)",
        r"\bsolutions?\s+(?:engineer|architect)",
        r"\bdba\b",
        r"\bdatabase\s+(?:engineer|admin)",

        # Technical leadership
        r"\btech(?:nical)?\s+lead\b",
        r"\bengineering\s+(?:manager|director|lead|vp|fellow)",
        r"\bcto\b",
        r"\bvp[\s,]+engineer",

        # Technical adjacent
        r"\bproduct\s+(?:manager|owner|lead|director|vp)\b",
        r"\btechnical\s+(?:program|project|product|writer|support|account)",
        r"\bscrum\s+master\b",

        # Design (UI/UX only)
        r"\b(?:ui|ux)\b",
        r"\bproduct\s+design",
        r"\bdesign\s+(?:engineer|technolog)",

        # Research
        r"\bresearch\s+(?:scientist|engineer)",
        r"\bapplied\s+scientist\b",

        # Other technical
        r"\brobotic",
        r"\bautomation\s+engineer",
        r"\brelease\s+(?:engineer|manager)",
        r"\bbuild\s+engineer",
        r"\btool(?:s|ing)\s+engineer",
        r"\bit\s+(?:engineer|specialist|admin|manager)",
    ]
]


def is_technical_role(title: str) -> bool:
    """True if the job title matches any technical-role pattern."""
    if not title:
        return False
    return any(pattern.search(title) for pattern in TECH_PATTERNS)


# ──────────── Combined filter ────────────


def filter_jobs(jobs: list[NormalizedJob], source: str) -> list[NormalizedJob]:
    """Keep only technical roles located in the US or Canada."""
    before = len(jobs)
    filtered = [job for job in jobs if is_technical_role(job["title"]) and is_us_or_canada(job["location"])]
    dropped = before - len(filtered)

    if dropped > 0:
        log(f"[Filter] {source}: {before} → {len(filtered)} (dropped {dropped}: non-tech or outside US/CA)")

    return filtered
