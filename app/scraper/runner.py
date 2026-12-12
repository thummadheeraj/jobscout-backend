"""Scraper runner: one-shot runs and the polling loop. Port of index.ts.

Usage: python -m app.scraper.runner [--once] [--sources a,b]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import platform
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable

import httpx

from ..store.base import JobStore
from .config import SCRAPER_CONFIG
from .dedup import cleanup_non_relevant_jobs, delete_stale_jobs, get_job_count, send_discord_log, trim_excess_jobs, upsert_jobs
from .filters import filter_jobs
from .jscompat import now_iso, now_ms
from .sources import arbeitnow, ashby, greenhouse, lever, remoteok, smartrecruiters, workable, workday
from .types import ScraperResult
from .utils import log, warn, write_run_log

# Per-source timeout: 5 minutes for fast sources, 0 = no timeout
FAST_TIMEOUT_MS = 5 * 60_000


@dataclass
class Source:
    name: str
    fn: Callable[[httpx.AsyncClient], Awaitable[ScraperResult]]
    timeout_ms: int


FAST_SOURCES: list[Source] = [
    Source("workable", workable.scrape, FAST_TIMEOUT_MS),
    Source("arbeitnow", arbeitnow.scrape, FAST_TIMEOUT_MS),
    Source("remoteok", remoteok.scrape, FAST_TIMEOUT_MS),
    Source("ashby", ashby.scrape, FAST_TIMEOUT_MS),
    Source("smartrecruiters", smartrecruiters.scrape, FAST_TIMEOUT_MS),
    Source("lever", lever.scrape, FAST_TIMEOUT_MS),
    Source("greenhouse", greenhouse.scrape, FAST_TIMEOUT_MS),
]

SLOW_SOURCES: list[Source] = [
    Source("workday", workday.scrape, 0),  # no timeout: Workday can take 1hr+
]

SOURCES: list[Source] = [*FAST_SOURCES, *SLOW_SOURCES]


def _print_config() -> None:
    c = SCRAPER_CONFIG
    log(f"[Config] maxJobsPerCompany={c.max_jobs_per_company or 'unlimited'} | concurrentFetches={c.concurrent_fetches}", "verbose")
    log(f"[Config] fetchDescriptions={c.content.fetch_descriptions} | maxDetailFetches={c.content.max_detail_fetches}", "verbose")
    log(f"[Config] dbBatchSize={c.db.batch_size} | maxJobAgeDays={c.max_job_age_days}", "verbose")
    log(f"[Config] pollInterval={c.poll_interval_ms / 1000:g}s | logLevel={c.log_level}", "verbose")


def _select_sources(names: list[str] | None) -> list[Source]:
    """The sources to run, in registry order. The TS always runs all of them; picking a subset is new here."""
    if names is None:
        return list(SOURCES)
    unknown = sorted(set(names) - {s.name for s in SOURCES})
    if unknown:
        raise ValueError(f"Unknown source(s): {', '.join(unknown)}. Available: {', '.join(s.name for s in SOURCES)}")
    return [s for s in SOURCES if s.name in names]


def _new_client() -> httpx.AsyncClient:
    # Node's fetch has no connection cap; httpx's default of 100 would make busy runs fail with pool timeouts.
    return httpx.AsyncClient(limits=httpx.Limits(max_connections=None, max_keepalive_connections=20))


async def _with_timeout(awaitable: Awaitable[ScraperResult], ms: int, label: str) -> ScraperResult:
    """Race a source against a timeout. Unlike the JS promise race, the source task is cancelled on timeout."""
    try:
        return await asyncio.wait_for(awaitable, ms / 1000)
    except TimeoutError:
        raise TimeoutError(f"{label} timed out after {ms / 1000:g}s") from None


async def scrape_source(source: Source, store: JobStore, client: httpx.AsyncClient) -> dict:
    """Run one source, filter and upsert its jobs, log the ingestion, and return its summary. Never raises."""
    name = source.name
    start_time = now_ms()
    log(f"[Scraper] ── {name} ──")

    try:
        if source.timeout_ms > 0:
            result = await _with_timeout(source.fn(client), source.timeout_ms, name)
        else:
            result = await source.fn(client)
        log(f"[Scraper] {name}: {len(result.jobs)} relevant jobs in {result.duration_ms}ms")

        if result.error:
            warn(f"[Scraper] {name} had errors: {result.error}")

        # Safety net: sources already pre-filter by role + location,
        # but run filter_jobs as a final guard before the store insert.
        jobs = filter_jobs(result.jobs, name)

        inserted = 0
        skipped = 0
        if jobs:
            inserted, skipped = await upsert_jobs(store, jobs)
            log(f"[Scraper] {name}: inserted {inserted}, skipped {skipped} duplicates")

        # (The TS logs process.memoryUsage() here at verbose level; there is no stdlib equivalent worth porting.)

        summary = {"name": name, "fetched": len(result.jobs), "inserted": inserted, "skipped": skipped, "duration_ms": now_ms() - start_time, "error": result.error}
    except Exception as err:
        message = str(err) or type(err).__name__
        warn(f"[Scraper] {name} failed:", message)
        summary = {"name": name, "fetched": 0, "inserted": 0, "skipped": 0, "duration_ms": now_ms() - start_time, "error": message}

    # Not in index.ts (it only wrote the local run log): record the ingestion through the store.
    try:
        await store.log_ingestion(name, summary["fetched"], summary["inserted"], summary["skipped"], summary["error"], summary["duration_ms"])
    except Exception as err:
        warn(f"[Scraper] {name}: failed to log ingestion:", err)

    return summary


async def _cleanup(store: JobStore) -> tuple[int, int, int]:
    """The three clean-up steps, each isolated so one failure doesn't block the rest.
    Returns (stale_deleted, trimmed, non_relevant_deleted)."""
    stale_deleted = 0
    trimmed = 0
    non_relevant_deleted = 0
    try:
        stale_deleted = await delete_stale_jobs(store, SCRAPER_CONFIG.max_job_age_days)
        if stale_deleted > 0:
            log(f"\n[Scraper] Cleaned up {stale_deleted} stale jobs (older than {SCRAPER_CONFIG.max_job_age_days} days)")
    except Exception as err:
        warn("[Scraper] Stale job cleanup failed:", err)
    try:
        # Hard cap on stored jobs
        trimmed = await trim_excess_jobs(store, SCRAPER_CONFIG.db.max_total_jobs)
        if trimmed > 0:
            log(f"[Scraper] Trimmed {trimmed} excess jobs (cap: {SCRAPER_CONFIG.db.max_total_jobs})")
    except Exception as err:
        warn("[Scraper] Excess job trimming failed:", err)
    try:
        # Purge legacy non-technical / non-US/CA jobs
        non_relevant_deleted = await cleanup_non_relevant_jobs(store)
        if non_relevant_deleted > 0:
            log(f"[Scraper] Purged {non_relevant_deleted} non-relevant jobs from DB")
    except Exception as err:
        warn("[Scraper] Non-relevant job cleanup failed:", err)
    return stale_deleted, trimmed, non_relevant_deleted


def _build_summary(
    heading: str,
    source_logs: list[dict],
    skipped_names: list[str],
    total_inserted: int,
    stale_deleted: int,
    trimmed: int,
    non_relevant_deleted: int,
    db_count: int,
) -> str:
    """The Discord message for a run or tick."""
    errors = [s for s in source_logs if s["error"]]
    lines = []
    for s in source_logs:
        mark = "❌" if s["error"] else "✅"
        detail = f" — {s['error']}" if s["error"] else ""
        lines.append(f"{mark} **{s['name']}**: {s['fetched']} matched, {s['inserted']} new ({s['duration_ms'] / 1000:.1f}s){detail}")
    if skipped_names:
        lines.append(f"⏭️ **Skipped**: {', '.join(skipped_names)} (still running or backed off)")
    removed_parts: list[str] = []
    if stale_deleted > 0:
        removed_parts.append(f"{stale_deleted} stale")
    if non_relevant_deleted > 0:
        removed_parts.append(f"{non_relevant_deleted} non-relevant")
    if trimmed > 0:
        removed_parts.append(f"{trimmed} trimmed")
    removed_summary = f"{', '.join(removed_parts)} removed, " if removed_parts else ""
    parts = [
        heading,
        *lines,
        f"**Total**: {total_inserted} new, {removed_summary}**{db_count if db_count >= 0 else '?'} jobs in DB**",
        f"⚠️ {len(errors)} source(s) had errors" if errors else "",
    ]
    return "\n".join(part for part in parts if part)


def _local_time() -> str:
    # JS toLocaleString() is locale-dependent; a fixed local-time format is used instead.
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def _notify(summary: str, client: httpx.AsyncClient) -> None:
    try:
        await send_discord_log(summary, client)
    except Exception as err:
        warn("[Scraper] Discord notification failed:", err)


async def run_scrape(
    store: JobStore,
    sources: list[str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[dict]:
    """Run the chosen sources once (all by default), store their jobs, clean up, and return one summary per source.

    Each summary is {name, fetched, inserted, skipped, duration_ms, error}; `error` is None on success.
    """
    selected = _select_sources(sources)
    owns_client = client is None
    if client is None:
        client = _new_client()
    try:
        run_start = now_ms()

        # Run all sources in parallel: fast sources finish quickly, slow sources (Workday) run
        # concurrently without blocking the rest. Each source has its own timeout so a hanging
        # API doesn't block the run.
        source_logs = list(await asyncio.gather(*(scrape_source(s, store, client) for s in selected)))

        total_jobs = sum(s["fetched"] for s in source_logs)
        total_inserted = sum(s["inserted"] for s in source_logs)

        stale_deleted, trimmed, non_relevant_deleted = await _cleanup(store)

        total_ms = now_ms() - run_start
        total_removed = stale_deleted + trimmed + non_relevant_deleted

        # Get actual store count after cleanup
        db_count = await get_job_count(store)

        heading = f"**Scraper Run** — {_local_time()} ({total_ms / 1000:.1f}s)"
        await _notify(_build_summary(heading, source_logs, [], total_inserted, stale_deleted, trimmed, non_relevant_deleted, db_count), client)

        log(f"\n[Scraper] Done — {total_jobs} matched, {total_inserted} inserted, {total_removed} removed in {total_ms / 1000:.1f}s")

        write_run_log({
            "timestamp": now_iso(),
            "mode": "once",
            "sources": source_logs,
            "totalFetched": total_jobs,
            "totalInserted": total_inserted,
            "staleDeleted": stale_deleted,
            "trimmed": trimmed,
            "duration_ms": total_ms,
        })

        return source_logs
    finally:
        if owns_client:
            await client.aclose()


# ─── Loop mode ───────────────────────────────────

# Per-source concurrency & backoff state (used in loop mode only)
_running: set[str] = set()
_error_counts: dict[str, int] = {}
_last_attempt_tick: dict[str, int] = {}
_tick_count = 0

MAX_BACKOFF_TICKS = 6


def _backoff_ticks(errors: int) -> int:
    return min(2 ** (errors - 1), MAX_BACKOFF_TICKS)


def _should_skip_due_to_backoff(name: str, current_tick: int) -> bool:
    errors = _error_counts.get(name, 0)
    if errors == 0:
        return False

    last_tick = _last_attempt_tick.get(name, 0)
    return (current_tick - last_tick) < _backoff_ticks(errors)


async def _run_source_guarded(source: Source, current_tick: int, store: JobStore, client: httpx.AsyncClient) -> dict | None:
    """Run a source unless it is still running from an earlier tick or backed off after errors (then None)."""
    name = source.name

    if name in _running:
        log(f"[Scraper] {name}: still running from previous tick — skipping")
        return None

    if _should_skip_due_to_backoff(name, current_tick):
        errors = _error_counts.get(name, 0)
        log(f"[Scraper] {name}: backed off ({errors} errors, retry in {_backoff_ticks(errors)} ticks)")
        return None

    _running.add(name)
    _last_attempt_tick[name] = current_tick

    try:
        result = await scrape_source(source, store, client)
        if result["error"]:
            _error_counts[name] = _error_counts.get(name, 0) + 1
        else:
            _error_counts.pop(name, None)
        return result
    except Exception as err:
        _error_counts[name] = _error_counts.get(name, 0) + 1
        message = str(err) or type(err).__name__
        warn(f"[Scraper] {name} guarded runner failed:", message)
        return {"name": name, "fetched": 0, "inserted": 0, "skipped": 0, "duration_ms": 0, "error": message}
    finally:
        _running.discard(name)


async def _tick(store: JobStore, client: httpx.AsyncClient, selected: list[Source]) -> None:
    """One polling-loop pass over the sources, followed by clean-up, the run log and the Discord summary."""
    global _tick_count
    _tick_count += 1
    tick_number = _tick_count  # the TS reads the shared counter again after awaits; a local copy keeps overlapping ticks apart
    tick_start = now_ms()
    log(f"\n{'=' * 60}")
    log(f"[Scraper] Tick #{tick_number} at {datetime.now().strftime('%H:%M:%S')}")

    results = await asyncio.gather(*(_run_source_guarded(s, tick_number, store, client) for s in selected))

    source_logs = [r for r in results if r is not None]
    skipped_names = [s.name for s, r in zip(selected, results) if r is None]

    total_jobs = sum(s["fetched"] for s in source_logs)
    total_inserted = sum(s["inserted"] for s in source_logs)

    stale_deleted, trimmed, non_relevant_deleted = await _cleanup(store)

    total_ms = now_ms() - tick_start
    total_removed = stale_deleted + trimmed + non_relevant_deleted
    log(f"\n[Scraper] Tick #{tick_number} done — {total_jobs} matched, {total_inserted} new, {total_removed} removed in {total_ms / 1000:.1f}s")

    write_run_log({
        "timestamp": now_iso(),
        "mode": "tick",
        "tick": tick_number,
        "sources": source_logs,
        "totalFetched": total_jobs,
        "totalInserted": total_inserted,
        "staleDeleted": stale_deleted,
        "trimmed": trimmed,
        "duration_ms": total_ms,
    })

    # Get actual store count after cleanup
    db_count = await get_job_count(store)

    heading = f"**Scraper Tick #{tick_number}** — {_local_time()}"
    await _notify(_build_summary(heading, source_logs, skipped_names, total_inserted, stale_deleted, trimmed, non_relevant_deleted, db_count), client)


def get_scraper_status() -> dict:
    """Scraper status info for health/metrics endpoints."""
    return {
        "running": len(_running) > 0,
        "tick_count": _tick_count,
        "source_count": len(SOURCES),
        "poll_interval_ms": SCRAPER_CONFIG.poll_interval_ms,
    }


async def run_forever(
    store: JobStore,
    sources: list[str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> None:
    """The polling loop (startScraper in the TS): tick now, then every poll_interval_ms, until cancelled.

    Like setInterval, a new tick starts on schedule even if the previous one is still going; the
    per-source guards keep a slow source from being started twice.
    """
    selected = _select_sources(sources)
    log(f"[Scraper] Starting — {len(selected)} sources | LOOP mode")
    log(f"[Scraper] Python {platform.python_version()} | PID {os.getpid()}")
    _print_config()

    log(f"[Scraper] Loop mode: ticking every {SCRAPER_CONFIG.poll_interval_ms / 1000:g}s with per-source guards")

    owns_client = client is None
    if client is None:
        client = _new_client()

    async def safe_tick() -> None:
        try:
            await _tick(store, client, selected)
        except Exception as err:
            warn("[Scraper] Tick failed:", err)

    ticks: set[asyncio.Task] = set()
    try:
        while True:
            task = asyncio.create_task(safe_tick())
            ticks.add(task)
            task.add_done_callback(ticks.discard)
            await asyncio.sleep(SCRAPER_CONFIG.poll_interval_ms / 1000)
    finally:
        for task in list(ticks):
            task.cancel()
        await asyncio.gather(*ticks, return_exceptions=True)
        if owns_client:
            await client.aclose()


# ─── CLI ─────────────────────────────────────────


def main(argv: list[str] | None = None) -> None:
    """CLI entry: one run with --once, otherwise the polling loop.

    Jobs go to Supabase when SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are set (pass --env-file to load them
    from a file), otherwise to data/jobs.json.
    """

    parser = argparse.ArgumentParser(prog="python -m app.scraper.runner", description="Run the job scraper.")
    parser.add_argument("--once", action="store_true", help="run a single scrape and exit (default: poll forever)")
    parser.add_argument("--sources", help=f"comma-separated subset of: {', '.join(s.name for s in SOURCES)}")
    parser.add_argument("--env-file", help="load settings from this file first, for example .env")
    args = parser.parse_args(argv)

    if args.env_file:
        from dotenv import load_dotenv

        if not load_dotenv(args.env_file):
            parser.error(f"could not read {args.env_file}")

    names = [n.strip() for n in args.sources.split(",") if n.strip()] if args.sources else None
    try:
        _select_sources(names)
    except ValueError as err:
        parser.error(str(err))

    from ..config import get_settings
    from ..store import build_job_store

    store = build_job_store(get_settings())
    log(f"[Scraper] Storing jobs in {type(store).__name__}")
    try:
        if args.once:
            log(f"[Scraper] Starting — {len(_select_sources(names))} sources | ONCE mode")
            _print_config()
            for s in asyncio.run(run_scrape(store, names)):
                status = f"error: {s['error']}" if s["error"] else "ok"
                print(f"{s['name']}: fetched {s['fetched']}, inserted {s['inserted']}, skipped {s['skipped']}, {s['duration_ms']}ms, {status}")
        else:
            asyncio.run(run_forever(store, names))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
