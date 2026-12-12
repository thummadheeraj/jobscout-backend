"""Dedup hashing, row preparation and store clean-up. Port of dedup.ts.

Everything the TS did against Supabase goes through the `JobStore` passed in.
"""
from __future__ import annotations

import hashlib
import math
import os

import httpx

from ..store.base import JobStore
from .config import SCRAPER_CONFIG
from .filters import is_technical_role, is_us_or_canada
from .jscompat import js_regex, js_trim, now_iso
from .types import NormalizedJob
from .utils import fetch, log, warn

_NON_ALNUM = js_regex(r"[^a-z0-9\s]")
_WHITESPACE_RUN = js_regex(r"\s+")


def normalize_for_hash(text: str) -> str:
    """Lowercase, drop everything but a-z, 0-9 and whitespace, collapse whitespace, trim."""
    return js_trim(_WHITESPACE_RUN.sub(" ", _NON_ALNUM.sub("", text.lower())))


def generate_dedup_hash(title: str, company: str, location: str) -> str:
    """sha256 hex of 'title|company|location' after normalisation. Must stay identical to dedup.ts."""
    hash_input = f"{normalize_for_hash(title)}|{normalize_for_hash(company)}|{normalize_for_hash(location)}"
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()


def prepare_rows(jobs: list[NormalizedJob]) -> list[dict]:
    """Turn normalized jobs into `jobs` table rows, dropping repeats of the same dedup hash within the batch."""
    max_desc_len = SCRAPER_CONFIG.content.max_description_length
    seen: set[str] = set()
    rows: list[dict] = []
    for job in jobs:
        dedup_hash = generate_dedup_hash(job["title"], job["company"], job["location"])
        if dedup_hash in seen:
            continue
        seen.add(dedup_hash)
        rows.append({
            "title": job["title"],
            "company": job["company"],
            "location": job["location"],
            "type": job["type"],
            "experience_level": job["experience_level"],
            "salary_min": job["salary_min"],
            "salary_max": job["salary_max"],
            "salary_currency": job["salary_currency"],
            "description": job["description"][:max_desc_len],
            "requirements": job["requirements"],
            "tags": job["tags"],
            "posted_at": job["posted_at"],
            "source": job["source"],
            "source_url": job["source_url"],
            "url": job["url"],
            "logo": job["logo"],
            "dedup_hash": dedup_hash,
            "external_id": job["external_id"],
            "is_active": True,
            "ingested_at": now_iso(),
        })
    return rows


async def upsert_jobs(store: JobStore, jobs: list[NormalizedJob]) -> tuple[int, int]:
    """Insert new jobs in batches. Returns (inserted, skipped), where skipped = len(jobs) - inserted as in the TS."""
    if not jobs:
        return 0, 0

    batch_size = SCRAPER_CONFIG.db.batch_size
    rows = prepare_rows(jobs)
    total_inserted = 0

    # Batch upsert to control memory usage. The store skips existing hashes and refreshes their
    # ingested_at, which is what the TS did with a second UPDATE per batch.
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        log(f"[DB] Upserting batch {i // batch_size + 1}/{math.ceil(len(rows) / batch_size)} ({len(batch)} rows)", "verbose")
        inserted, _ = await store.upsert_jobs(batch)
        total_inserted += inserted

    return total_inserted, len(jobs) - total_inserted


async def delete_stale_jobs(store: JobStore, max_age_days: int) -> int:
    """Delete stale jobs based on two criteria:
    1. ingested_at: not seen in any source API for max_age_days (job removed/filled)
    2. posted_at: older than max_age_days (catches sources without real dates, where
       posted_at was set to "now" at first scrape and never updates)
    """
    try:
        # One filtered delete in the store, not a scan of every row.
        stale_by_ingestion = await store.delete_not_seen_since(max_age_days)
    except Exception as err:
        warn(f"Failed to delete stale jobs (not seen in API): {err}")
        stale_by_ingestion = 0
    if stale_by_ingestion:
        log(f"[DB] Deleted {stale_by_ingestion} stale jobs (not seen in API)", "verbose")

    try:
        stale_by_posted = await store.delete_stale_jobs(max_age_days)
    except Exception as err:
        warn(f"Failed to delete stale jobs (old posted_at): {err}")
        stale_by_posted = 0

    return stale_by_ingestion + stale_by_posted


async def trim_excess_jobs(store: JobStore, max_total_jobs: int) -> int:
    """If the store exceeds max_total_jobs, delete the oldest jobs to stay within budget."""
    if max_total_jobs <= 0:
        return 0

    try:
        count = await store.count_jobs()
    except Exception as err:
        warn(f"Failed to count jobs: {err}")
        return 0

    excess = count - max_total_jobs
    if excess <= 0:
        log(f"[DB] Job count {count} is within limit ({max_total_jobs})", "verbose")
        return 0

    log(f"[DB] Job count {count} exceeds limit {max_total_jobs} by {excess} — trimming oldest")
    return await store.trim_excess_jobs(max_total_jobs)


async def get_job_count(store: JobStore) -> int:
    """Current total job count in the store, or -1 if it cannot be read."""
    try:
        return await store.count_jobs()
    except Exception as err:
        warn(f"Failed to count jobs: {err}")
        return -1


async def cleanup_non_relevant_jobs(store: JobStore) -> int:
    """Delete stored jobs that no longer pass the is_technical_role + is_us_or_canada filters
    (legacy data from before pre-filtering was added at the source level)."""
    # The filters only read title and location, so only those two columns are fetched.
    deleted = await store.delete_where(
        lambda job: not is_technical_role(job.get("title") or "") or not is_us_or_canada(job.get("location") or ""),
        columns=["title", "location"],
    )
    if deleted:
        log(f"[Cleanup] Deleted {deleted} non-relevant jobs ({deleted} total so far)", "verbose")
    return deleted


async def send_discord_log(message: str, client: httpx.AsyncClient) -> None:
    """Post a run summary to the Discord webhook. Does nothing unless DISCORD_WEBHOOK_URL is set."""
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL")
    if not webhook_url:
        log("[Discord] DISCORD_WEBHOOK_URL not set — skipping notification", "verbose")
        return

    # Discord has a 2000 character limit
    truncated = message[:1900] + "\n... (truncated)" if len(message) > 1900 else message

    try:
        res = await fetch(
            client,
            webhook_url,
            method="POST",
            headers={"Content-Type": "application/json"},
            json_body={"content": truncated},
            timeout_ms=5000,
        )
        if not res.is_success:
            warn(f"[Discord] Webhook returned {res.status_code}: {res.text}")
    except Exception as err:
        warn("[Discord] Failed to send:", err)
