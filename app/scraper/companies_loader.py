"""Company lists per ATS platform: the curated list merged with discovered entries. Port of companies-loader.ts."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import TypedDict

from .jscompat import js_trim

_DATA_DIR = Path(__file__).parent / "data"


class CompanySlug(TypedDict):
    id: str
    name: str


class WorkdayCompany(TypedDict):
    name: str
    subdomain: str
    instance: int
    site: str


class CompaniesConfig(TypedDict):
    greenhouse: list[CompanySlug]
    lever: list[CompanySlug]
    workday: list[WorkdayCompany]
    smartrecruiters: list[CompanySlug]
    ashby: list[CompanySlug]
    workable: list[CompanySlug]


def _load(name: str):
    return json.loads((_DATA_DIR / name).read_text(encoding="utf-8"))


BLOCKED_IDS = {
    "new",
    "help",
    "general",
    "lever",
    "workday",
    "smartrecruiters",
}

_VALID_ID = re.compile(r"[A-Za-z0-9._-]{3,80}")  # used with fullmatch: the TS pattern is anchored with ^ and $


def is_valid_discovered_entry(entry: dict) -> bool:
    """Reject discovered entries with no id/name, no job count, or an implausible or blocked id."""
    if not entry.get("id") or not entry.get("name"):
        return False
    jobs = entry.get("jobs")
    # Number.isFinite: true only for real numbers, never for numeric strings
    if isinstance(jobs, bool) or not isinstance(jobs, (int, float)) or not math.isfinite(jobs) or jobs < 1:
        return False

    normalized_id = js_trim(entry["id"])
    if not _VALID_ID.fullmatch(normalized_id):
        return False
    if normalized_id.lower() in BLOCKED_IDS:
        return False

    return True


def merge_discovered(platform: str, base_list: list[CompanySlug], discovered_entries: list[dict]) -> list[CompanySlug]:
    """Append valid discovered companies for the platform (most jobs first), skipping ids already present."""
    merged = list(base_list)
    seen_ids = {js_trim(company["id"]).lower() for company in base_list}

    entries = [e for e in discovered_entries if e.get("platform") == platform and is_valid_discovered_entry(e)]
    entries.sort(key=lambda e: e["jobs"], reverse=True)  # stable, like Array.prototype.sort

    for entry in entries:
        company_id = js_trim(entry["id"])
        key = company_id.lower()
        if key in seen_ids:
            continue

        seen_ids.add(key)
        merged.append({"id": company_id, "name": js_trim(entry["name"]) or company_id})

    return merged


_cached_companies: CompaniesConfig | None = None


def get_companies_for_scraping() -> CompaniesConfig:
    """The merged company lists, loaded once and cached."""
    global _cached_companies
    if _cached_companies is not None:
        return _cached_companies

    source = _load("companies.json")
    discovered = [*_load("discovered.json"), *_load("discovered2.json")]
    _cached_companies = {
        "greenhouse": merge_discovered("greenhouse", source["greenhouse"], discovered),
        "lever": merge_discovered("lever", source["lever"], discovered),
        "workday": list(source["workday"]),
        "smartrecruiters": merge_discovered("smartrecruiters", source["smartrecruiters"], discovered),
        "ashby": merge_discovered("ashby", source["ashby"], discovered),
        "workable": source.get("workable") or [],
    }

    return _cached_companies
