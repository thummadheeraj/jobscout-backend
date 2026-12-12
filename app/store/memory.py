"""In-memory job store. Used for local development and tests, and until Supabase is configured.

Optionally persists to a JSON file so a dev server keeps its scraped jobs across restarts.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .base import DATE_WINDOWS_HOURS, JobQuery


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | None) -> datetime:
    """Parse an ISO timestamp. Anything unreadable sorts as the oldest possible job."""
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _terms(text: str) -> list[str]:
    return [t for t in re.split(r"\s+", text.lower().strip()) if t]


def _relevance(job: dict, terms: list[str]) -> int:
    """Title matches weigh most, then company, then description (mirrors the Postgres search weights A/B/C)."""
    title, company, desc = job.get("title", "").lower(), job.get("company", "").lower(), job.get("description", "").lower()
    return sum(4 * (t in title) + 2 * (t in company) + (t in desc) for t in terms)


class MemoryJobStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._jobs: dict[str, dict] = {}  # keyed by dedup_hash
        self.ingestion_log: list[dict] = []
        self._path = Path(path) if path else None
        if self._path and self._path.exists():
            try:
                for job in json.loads(self._path.read_text()):
                    self._jobs[job["dedup_hash"]] = job
            except (OSError, ValueError, KeyError):
                self._jobs = {}

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(list(self._jobs.values())))

    # ── reads ──
    async def query_jobs(self, q: JobQuery) -> tuple[list[dict], int]:
        rows = [j for j in self._jobs.values() if j.get("is_active", True)]
        if q.ids:
            wanted = set(q.ids)
            rows = [j for j in rows if j["id"] in wanted]
        terms = _terms(q.keyword)
        if terms:
            rows = [j for j in rows if all(t in f"{j.get('title', '')} {j.get('company', '')} {j.get('description', '')}".lower() for t in terms)]
        if q.location.strip():
            needle = q.location.strip().lower()
            rows = [j for j in rows if needle in j.get("location", "").lower()]
        if q.types:
            rows = [j for j in rows if j.get("type") in q.types]
        if q.experience_levels:
            rows = [j for j in rows if j.get("experience_level") in q.experience_levels]
        if q.sources:
            rows = [j for j in rows if j.get("source") in q.sources]
        if q.role.strip():
            alts = [a.strip().lower() for a in re.split(r"\s+OR\s+", q.role, flags=re.IGNORECASE) if a.strip()]
            rows = [j for j in rows if any(a in j.get("title", "").lower() for a in alts)]
        if q.salary_min > 0:
            rows = [j for j in rows if (j.get("salary_max") or 0) >= q.salary_min]
        if q.salary_max > 0:
            rows = [j for j in rows if j.get("salary_min") is not None and j["salary_min"] <= q.salary_max]
        hours = DATE_WINDOWS_HOURS.get(q.date_posted)
        if hours:
            cutoff = _now() - timedelta(hours=hours)
            rows = [j for j in rows if parse_ts(j.get("posted_at")) >= cutoff]

        newest_first = lambda j: parse_ts(j.get("posted_at"))  # noqa: E731
        if q.sort == "salary-high":
            rows.sort(key=lambda j: (j.get("salary_max") is not None, j.get("salary_max") or 0), reverse=True)
        elif q.sort == "salary-low":
            rows.sort(key=lambda j: (j.get("salary_min") is None, j.get("salary_min") or 0))
        elif q.sort == "relevance" and terms:
            rows.sort(key=lambda j: (_relevance(j, terms), newest_first(j)), reverse=True)
        else:
            rows.sort(key=newest_first, reverse=True)

        total = len(rows)
        start = (q.page - 1) * q.page_size
        return rows[start : start + q.page_size], total

    async def get_job(self, job_id: str) -> dict | None:
        return next((j for j in self._jobs.values() if j["id"] == job_id), None)

    async def count_jobs(self) -> int:
        return len(self._jobs)

    # ── writes ──
    async def upsert_jobs(self, jobs: list[dict]) -> tuple[int, int]:
        inserted = skipped = 0
        now = _now().isoformat()
        for job in jobs:
            key = job["dedup_hash"]
            if key in self._jobs:
                self._jobs[key]["ingested_at"] = now
                skipped += 1
                continue
            self._jobs[key] = {"is_active": True, "requirements": [], "tags": [], "logo": None, **job, "id": job.get("id") or str(uuid.uuid4()), "ingested_at": now}
            inserted += 1
        self._save()
        return inserted, skipped

    async def delete_where(self, should_delete: Callable[[dict], bool], columns: list[str] | None = None) -> int:
        doomed = [k for k, j in self._jobs.items() if should_delete(j)]
        for k in doomed:
            del self._jobs[k]
        if doomed:
            self._save()
        return len(doomed)

    async def delete_stale_jobs(self, max_age_days: int) -> int:
        cutoff = _now() - timedelta(days=max_age_days)
        return await self.delete_where(lambda j: parse_ts(j.get("posted_at")) < cutoff)

    async def delete_not_seen_since(self, max_age_days: int) -> int:
        cutoff = _now() - timedelta(days=max_age_days)
        # A job with no ingested_at never matches, like a SQL NULL comparison.
        return await self.delete_where(lambda j: bool(j.get("ingested_at")) and parse_ts(j.get("ingested_at")) < cutoff)

    async def trim_excess_jobs(self, max_jobs: int) -> int:
        if len(self._jobs) <= max_jobs:
            return 0
        ordered = sorted(self._jobs.values(), key=lambda j: parse_ts(j.get("posted_at")), reverse=True)
        keep = {j["dedup_hash"] for j in ordered[:max_jobs]}
        return await self.delete_where(lambda j: j["dedup_hash"] not in keep)

    async def log_ingestion(self, source: str, fetched: int, inserted: int, skipped: int, error: str | None, duration_ms: int) -> None:
        self.ingestion_log.append(
            {"source": source, "jobs_fetched": fetched, "jobs_inserted": inserted, "jobs_skipped": skipped, "error": error, "duration_ms": duration_ms, "created_at": _now().isoformat()}
        )
