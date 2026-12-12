"""Storage interface for jobs. The API and the scraper only talk to this, never to a database directly.

A job row is a plain dict with the same columns as the `jobs` table:
    id, title, company, location, type, experience_level, salary_min, salary_max, salary_currency,
    description, requirements (list[str]), tags (list[str]), posted_at (ISO 8601 string), source,
    source_url, url, logo, dedup_hash, external_id, is_active, ingested_at (ISO 8601 string)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol


@dataclass
class JobQuery:
    keyword: str = ""
    location: str = ""
    types: list[str] = field(default_factory=list)
    experience_levels: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    role: str = ""  # title filter, supports "devops OR sre"
    ids: list[str] = field(default_factory=list)
    salary_min: int = 0
    salary_max: int = 0
    date_posted: str = "any"  # any | 1h | 5h | 24h | 2d | 3d
    sort: str = "date"  # relevance | date | salary-high | salary-low
    page: int = 1
    page_size: int = 24


DATE_WINDOWS_HOURS = {"1h": 1, "5h": 5, "24h": 24, "2d": 48, "3d": 72}


class JobStore(Protocol):
    async def query_jobs(self, q: JobQuery) -> tuple[list[dict], int]:
        """Active jobs matching the query, one page of them, plus the total match count."""

    async def get_job(self, job_id: str) -> dict | None: ...

    async def upsert_jobs(self, jobs: list[dict]) -> tuple[int, int]:
        """Insert rows keyed by `dedup_hash`. Existing hashes are skipped (their ingested_at is refreshed).
        Returns (inserted, skipped)."""

    async def delete_stale_jobs(self, max_age_days: int) -> int:
        """Delete jobs posted more than `max_age_days` ago. Returns how many were removed."""

    async def trim_excess_jobs(self, max_jobs: int) -> int:
        """Keep only the newest `max_jobs` by posted_at. Returns how many were removed."""

    async def delete_not_seen_since(self, max_age_days: int) -> int:
        """Delete jobs no source has returned for `max_age_days` (by ingested_at). Returns how many were removed."""

    async def delete_where(self, should_delete: Callable[[dict], bool], columns: list[str] | None = None) -> int:
        """Delete every job the predicate matches. Returns how many were removed.

        `columns` names the fields the predicate reads, so a database-backed store can fetch only those instead
        of whole rows. The predicate must not read any other field."""

    async def count_jobs(self) -> int: ...

    async def log_ingestion(self, source: str, fetched: int, inserted: int, skipped: int, error: str | None, duration_ms: int) -> None: ...
