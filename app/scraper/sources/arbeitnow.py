"""Arbeitnow job board API. Port of sources/arbeitnow.ts."""
from __future__ import annotations

import httpx

from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import ms_to_iso, now_iso, now_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, warn


def _created_iso(job: dict) -> str:
    """created_at (Unix seconds) as an ISO string; now when it is missing or 0."""
    return ms_to_iso(job["created_at"] * 1000) if job.get("created_at") else now_iso()


def _location(job: dict) -> str:
    return job.get("location") or ("Remote" if job.get("remote") else "Unknown")


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Fetch up to 5 pages of the Arbeitnow feed and normalize fresh, relevant jobs. Failures come back in `error`."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    page = 1
    max_pages = 5  # Cap pages to avoid excessive requests

    try:
        while page <= max_pages:
            res = await fetch(
                client,
                f"https://www.arbeitnow.com/api/job-board-api?page={page}",
                headers={"Accept": "application/json", "User-Agent": "JobNudge/1.0"},
                timeout_ms=15000,
            )

            if not res.is_success:
                break

            data = res.json()
            if not data.get("data") or not isinstance(data["data"], list):
                break

            all_fresh = [job for job in data["data"] if is_job_fresh(_created_iso(job), SCRAPER_CONFIG.max_job_age_days)]

            # Pre-filter: drop non-tech and non-US/CA before normalization
            fresh_jobs = [job for job in all_fresh if is_technical_role(job.get("title")) and is_us_or_canada(_location(job))]

            log(f"[Arbeitnow] Page {page}: {len(fresh_jobs)} relevant / {len(all_fresh)} fresh / {len(data['data'])} total", "verbose")

            for job in fresh_jobs:
                description = html_to_text(job.get("description"))
                combined_text = f"{job['title']} {description} {' '.join(job.get('job_types') or [])}"
                salary = parse_salary(description)

                all_jobs.append({
                    "title": clean_text(job["title"]),
                    "company": clean_text(job.get("company_name")),
                    "location": _location(job),
                    "type": "remote" if job.get("remote") else infer_job_type(combined_text),
                    "experience_level": infer_experience_level(combined_text),
                    "salary_min": salary["min"],
                    "salary_max": salary["max"],
                    "salary_currency": "EUR",
                    "description": description[:SCRAPER_CONFIG.content.max_description_length],
                    "requirements": [],
                    "tags": job["tags"][:10] if job.get("tags") else extract_tags(job["title"], description),
                    "posted_at": sanitize_date(_created_iso(job)),
                    "source": "arbeitnow",
                    "source_url": job.get("url"),
                    "url": job.get("url"),
                    "logo": None,
                    "external_id": f"anow-{job.get('slug')}",
                })

            # Stop if no more pages. `meta` is read without a guard, as in the TS: if it is missing the
            # error is reported and the jobs collected so far are kept.
            if not (data.get("links") or {}).get("next"):
                break
            last_page = data["meta"].get("last_page")
            if isinstance(last_page, (int, float)) and page >= last_page:
                break
            page += 1

        log(f"[Arbeitnow] Total: {len(all_jobs)} fresh jobs across {page} pages", "verbose")
        return ScraperResult(source="arbeitnow", jobs=all_jobs, duration_ms=now_ms() - start)
    except Exception as err:
        message = str(err) or type(err).__name__
        warn("[Arbeitnow] Failed:", message)
        return ScraperResult(source="arbeitnow", jobs=all_jobs, error=message, duration_ms=now_ms() - start)
