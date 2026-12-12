"""Delay, logging and HTTP helpers. Port of utils.ts, plus `fetch`, which stands in for the JS global."""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path
from typing import Any

import httpx

from .config import SCRAPER_CONFIG

_sleep = asyncio.sleep  # indirection so tests can skip the delays


async def random_delay(min_ms: float, max_ms: float) -> None:
    """Sleep for a random time between min_ms and max_ms."""
    delay = min_ms + random.random() * (max_ms - min_ms)
    await _sleep(delay / 1000)


def log(message: str, level: str = "normal") -> None:
    """Print the message if `level` is within the configured log level."""
    levels = {"quiet": 0, "normal": 1, "verbose": 2}
    if levels[level] <= levels[SCRAPER_CONFIG.log_level]:
        print(message)


def warn(*parts: object) -> None:
    """console.warn / console.error: always printed, to stderr."""
    print(*parts, file=sys.stderr)


async def fetch(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    timeout_ms: int,
    method: str = "GET",
    json_body: Any = None,
) -> httpx.Response:
    """Send one request the way the TS `fetch(url, {headers, signal: AbortSignal.timeout(ms)})` calls do."""
    seconds = timeout_ms / 1000
    # AbortSignal.timeout is a deadline for the whole request; httpx timeouts are per phase, so enforce both.
    async with asyncio.timeout(seconds):
        # fetch follows redirects by default; httpx does not.
        return await client.request(method, url, headers=headers, json=json_body, timeout=seconds, follow_redirects=True)


# ─── Local file logger for scraper run summaries ─────────────

LOGS_DIR = Path.cwd() / "logs"


def write_run_log(summary: dict) -> None:
    """Append one run summary as a JSON line to logs/scraper.jsonl."""
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with (LOGS_DIR / "scraper.jsonl").open("a") as f:
            f.write(json.dumps(summary) + "\n")
    except Exception:
        pass  # Logging should never crash the scraper
