"""Job store backed by Supabase (PostgREST), using the service role key.

Mirrors the queries JobNudge's TypeScript service makes. It is written against the PostgREST API and tested
with mocked HTTP only: it has not been run against a real Supabase project yet.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

from .base import DATE_WINDOWS_HOURS, JobQuery

# The columns the API returns. Leaving out search_vector (a large generated index column) and the scraper's
# bookkeeping fields roughly halves what each job search downloads.
JOB_COLUMNS = "id,title,company,location,type,experience_level,salary_min,salary_max,salary_currency,description,requirements,tags,posted_at,source,url,logo,is_active"

_UNSAFE = re.compile(r"""[%_\\'"(),.:*]""")


def sanitize_filter(value: str) -> str:
    """Strip PostgREST filter special characters so user input cannot change the filter."""
    return _UNSAFE.sub("", value).strip()


def _in(values: list[str]) -> str:
    return "in.(" + ",".join('"' + sanitize_filter(v) + '"' for v in values) + ")"


def _total(res: httpx.Response) -> int:
    """PostgREST reports the match count as `Content-Range: 0-23/1234`."""
    tail = res.headers.get("content-range", "").rpartition("/")[2]
    return int(tail) if tail.isdigit() else 0


class SupabaseError(Exception):
    pass


class SupabaseJobStore:
    def __init__(self, url: str, service_role_key: str, client: httpx.AsyncClient | None = None, batch_size: int = 500) -> None:
        self._base = f"{url.rstrip('/')}/rest/v1"
        self._headers = {"apikey": service_role_key, "Authorization": f"Bearer {service_role_key}", "Content-Type": "application/json"}
        self._client = client or httpx.AsyncClient(timeout=30)
        self._batch = batch_size

    async def _request(self, method: str, table: str, *, params=None, json=None, prefer: str | None = None) -> httpx.Response:
        headers = dict(self._headers)
        if prefer:
            headers["Prefer"] = prefer
        try:
            res = await self._client.request(method, f"{self._base}/{table}", params=params, json=json, headers=headers)
        except httpx.HTTPError as e:
            raise SupabaseError(f"Could not reach the database ({type(e).__name__}).") from e
        if res.status_code >= 400:
            raise SupabaseError(f"Database request failed ({res.status_code}).")
        return res

    # ── reads ──
    async def query_jobs(self, q: JobQuery) -> tuple[list[dict], int]:
        params: list[tuple[str, str]] = [("select", JOB_COLUMNS), ("is_active", "eq.true")]
        if q.ids:
            params.append(("id", _in(q.ids)))
        if q.keyword:
            params.append(("search_vector", f"wfts.{q.keyword}"))
        if q.location and sanitize_filter(q.location):
            params.append(("location", f"ilike.*{sanitize_filter(q.location)}*"))
        if q.types:
            params.append(("type", _in(q.types)))
        if q.experience_levels:
            params.append(("experience_level", _in(q.experience_levels)))
        if q.sources:
            params.append(("source", _in(q.sources)))
        if q.role:
            terms = [t for t in (sanitize_filter(t) for t in re.split(r"\s+OR\s+", q.role, flags=re.IGNORECASE)) if t]
            if len(terms) == 1:
                params.append(("title", f"ilike.*{terms[0]}*"))
            elif terms:
                params.append(("or", "(" + ",".join(f"title.ilike.*{t}*" for t in terms) + ")"))
        if q.salary_min > 0:
            params.append(("salary_max", f"gte.{q.salary_min}"))
        if q.salary_max > 0:
            params.append(("salary_min", f"lte.{q.salary_max}"))
        hours = DATE_WINDOWS_HOURS.get(q.date_posted)
        if hours:
            params.append(("posted_at", f"gte.{(datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()}"))
        order = {"salary-high": "salary_max.desc.nullslast", "salary-low": "salary_min.asc.nullslast"}.get(q.sort, "posted_at.desc")
        params += [("order", order), ("offset", str((q.page - 1) * q.page_size)), ("limit", str(q.page_size))]
        res = await self._request("GET", "jobs", params=params, prefer="count=exact")
        return res.json(), _total(res)

    async def get_job(self, job_id: str) -> dict | None:
        res = await self._request("GET", "jobs", params={"id": f"eq.{sanitize_filter(job_id)}", "select": JOB_COLUMNS, "limit": "1"})
        rows = res.json()
        return rows[0] if rows else None

    async def count_jobs(self) -> int:
        res = await self._request("GET", "jobs", params={"select": "id", "limit": "1"}, prefer="count=exact")
        return _total(res)

    # ── writes ──
    async def upsert_jobs(self, jobs: list[dict]) -> tuple[int, int]:
        inserted = 0
        now = datetime.now(timezone.utc).isoformat()
        for i in range(0, len(jobs), self._batch):
            batch = jobs[i : i + self._batch]
            res = await self._request(
                "POST", "jobs", params={"on_conflict": "dedup_hash", "select": "dedup_hash"}, json=batch,
                prefer="resolution=ignore-duplicates,return=representation",
            )
            new = {row["dedup_hash"] for row in res.json()}
            inserted += len(new)
            # Rows that already existed were seen again just now: refresh ingested_at so they are not treated as stale.
            seen = [j["dedup_hash"] for j in batch if j["dedup_hash"] not in new]
            for k in range(0, len(seen), 100):
                await self._request("PATCH", "jobs", params={"dedup_hash": _in(seen[k : k + 100])}, json={"ingested_at": now}, prefer="return=minimal")
        return inserted, len(jobs) - inserted

    async def _delete(self, params: dict[str, str]) -> int:
        res = await self._request("DELETE", "jobs", params={**params, "select": "id"}, prefer="return=representation")
        return len(res.json())

    async def delete_stale_jobs(self, max_age_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        return await self._delete({"posted_at": f"lt.{cutoff}"})

    async def delete_not_seen_since(self, max_age_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        return await self._delete({"ingested_at": f"lt.{cutoff}"})

    async def trim_excess_jobs(self, max_jobs: int) -> int:
        if await self.count_jobs() <= max_jobs:
            return 0
        # The posted_at of the first job past the limit: everything older than it goes.
        res = await self._request("GET", "jobs", params={"select": "posted_at", "order": "posted_at.desc", "offset": str(max_jobs), "limit": "1"})
        rows = res.json()
        return await self._delete({"posted_at": f"lt.{rows[0]['posted_at']}"}) if rows else 0

    async def delete_where(self, should_delete: Callable[[dict], bool], columns: list[str] | None = None) -> int:
        """Arbitrary Python predicates cannot run in the database, so page through the table and delete by id.

        Pass `columns` whenever possible: fetching whole rows downloads every job description on every call."""
        select = ",".join(dict.fromkeys(["id", *columns])) if columns else "*"
        doomed: list[str] = []
        offset = 0
        while True:
            res = await self._request("GET", "jobs", params={"select": select, "order": "id.asc", "offset": str(offset), "limit": "1000"})
            rows = res.json()
            doomed += [r["id"] for r in rows if should_delete(r)]
            if len(rows) < 1000:
                break
            offset += 1000
        for i in range(0, len(doomed), 100):
            await self._delete({"id": _in(doomed[i : i + 100])})
        return len(doomed)

    async def log_ingestion(self, source: str, fetched: int, inserted: int, skipped: int, error: str | None, duration_ms: int) -> None:
        row = {"source": source, "jobs_fetched": fetched, "jobs_inserted": inserted, "jobs_skipped": skipped, "error": error, "duration_ms": duration_ms}
        await self._request("POST", "ingestion_log", json=row, prefer="return=minimal")

    async def aclose(self) -> None:
        await self._client.aclose()
