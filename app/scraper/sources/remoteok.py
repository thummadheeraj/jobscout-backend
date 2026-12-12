"""RemoteOK public feed. Port of sources/remoteok.ts."""
from __future__ import annotations

import httpx

from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import now_iso, now_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, warn


def _positive(value: object) -> bool:
    """JS `value > 0` for a JSON number; a missing value is not positive."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Fetch the RemoteOK feed and normalize fresh, relevant jobs. Failures come back in `error`."""
    start = now_ms()

    try:
        res = await fetch(
            client,
            "https://remoteok.com/api",
            headers={"Accept": "application/json", "User-Agent": "JobNudge/1.0"},
            timeout_ms=20000,
        )

        if not res.is_success:
            return ScraperResult(source="remoteok", jobs=[], error=f"HTTP {res.status_code}", duration_ms=now_ms() - start)

        data = res.json()
        if not isinstance(data, list):
            raise TypeError("data.filter is not a function")  # what the TS throws for a non-array payload

        # First element is legal/ToS notice, skip it
        jobs = [item for item in data if item.get("position") and item.get("company")]

        all_fresh = [job for job in jobs if is_job_fresh(job.get("date") or now_iso(), SCRAPER_CONFIG.max_job_age_days)]

        # Pre-filter: drop non-tech and non-US/CA before normalization
        fresh_jobs = [
            job for job in all_fresh
            if is_technical_role(job["position"]) and is_us_or_canada(job.get("location") or "Remote")
        ]

        log(f"[RemoteOK] {len(fresh_jobs)} relevant / {len(all_fresh)} fresh / {len(jobs)} total", "verbose")

        normalized: list[NormalizedJob] = []
        for job in fresh_jobs:
            description = html_to_text(job.get("description"))
            combined_text = f"{job['position']} {description}"
            if _positive(job.get("salary_min")) or _positive(job.get("salary_max")):
                salary = {"min": job.get("salary_min") or None, "max": job.get("salary_max") or None}
            else:
                salary = parse_salary(description)
            fallback_url = f"https://remoteok.com/remote-jobs/{job.get('slug')}"

            normalized.append({
                "title": clean_text(job["position"]),
                "company": clean_text(job["company"]),
                "location": job.get("location") or "Remote",
                "type": "remote",
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": job["tags"][:10] if job.get("tags") else extract_tags(job["position"], description),
                "posted_at": sanitize_date(job.get("date")),
                "source": "remoteok",
                "source_url": job.get("url") or fallback_url,
                "url": job.get("apply_url") or job.get("url") or fallback_url,
                "logo": job.get("company_logo") or job.get("logo") or None,
                "external_id": f"rok-{job.get('id')}",
            })

        return ScraperResult(source="remoteok", jobs=normalized, duration_ms=now_ms() - start)
    except Exception as err:
        message = str(err) or type(err).__name__
        warn("[RemoteOK] Failed:", message)
        return ScraperResult(source="remoteok", jobs=[], error=message, duration_ms=now_ms() - start)
