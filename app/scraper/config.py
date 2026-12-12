"""Scraper settings. Port of scraper.config.ts (camelCase keys became snake_case).

Two values differ from JobNudge on purpose: jobs are kept for 7 days instead of 2 (a 2-day window left the board
too thin), and the hard cap is 5,000 jobs instead of 15,000 (a safety limit well above what the filters let in).
Both can be overridden with SCRAPER_MAX_JOB_AGE_DAYS and SCRAPER_MAX_TOTAL_JOBS.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass
class ContentConfig:
    # Fetch full job descriptions (extra API calls for detail pages)
    fetch_descriptions: bool = True
    # Max detail pages to fetch per company per source run
    max_detail_fetches: int = 50
    # Truncate descriptions to save storage
    max_description_length: int = 8000


@dataclass
class DbConfig:
    batch_size: int = 200
    # Hard cap on total stored jobs: a safety limit so a misbehaving source cannot fill the database
    max_total_jobs: int = field(default_factory=lambda: _env_int("SCRAPER_MAX_TOTAL_JOBS", 5_000))


@dataclass
class ScraperConfig:
    # No per-company cap: the freshness filter is the natural limiter. 0 = no limit
    max_jobs_per_company: int = 0
    # Max concurrent HTTP fetches (API calls in parallel)
    concurrent_fetches: int = 20
    content: ContentConfig = field(default_factory=ContentConfig)
    db: DbConfig = field(default_factory=DbConfig)
    # Only keep jobs posted within this many days
    max_job_age_days: int = field(default_factory=lambda: _env_int("SCRAPER_MAX_JOB_AGE_DAYS", 7))
    # Interval in ms between scraper runs (20 minutes)
    poll_interval_ms: int = 20 * 60_000
    # 'verbose' | 'normal' | 'quiet'
    log_level: str = field(default_factory=lambda: os.environ.get("SCRAPER_LOG_LEVEL") or "normal")


SCRAPER_CONFIG = ScraperConfig()
