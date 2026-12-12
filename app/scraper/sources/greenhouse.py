"""Greenhouse job boards. Port of sources/greenhouse.ts."""
from __future__ import annotations

import asyncio

import httpx

from ..companies_loader import CompanySlug, get_companies_for_scraping
from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import now_iso, now_ms, parse_date_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, random_delay, warn

companies = get_companies_for_scraping()


def _location_name(job: dict) -> str:
    return (job.get("location") or {}).get("name") or "Remote"


async def fetch_company_jobs(client: httpx.AsyncClient, company: CompanySlug) -> list[NormalizedJob]:
    """Fresh, relevant jobs for one Greenhouse board; any failure yields an empty list."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{company['id']}/jobs?content=true"

    try:
        res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=15000)

        if not res.is_success:
            return []

        data = res.json()
        if not data.get("jobs") or not isinstance(data["jobs"], list):
            return []

        fresh_jobs = [
            job for job in data["jobs"]
            if is_job_fresh(job.get("updated_at") or now_iso(), SCRAPER_CONFIG.max_job_age_days)
        ]
        # Newest first. An unparseable date sorts as 0 here; in JS it makes the comparator return NaN.
        fresh_jobs.sort(key=lambda job: parse_date_ms(job.get("updated_at") or 0) or 0, reverse=True)

        # Pre-filter: drop non-tech and non-US/CA jobs BEFORE expensive html_to_text processing
        relevant = [job for job in fresh_jobs if is_technical_role(job.get("title")) and is_us_or_canada(_location_name(job))]

        log(f"[Greenhouse] {company['name']}: {len(relevant)} relevant / {len(fresh_jobs)} fresh / {len(data['jobs'])} total", "verbose")

        if SCRAPER_CONFIG.max_jobs_per_company > 0:
            fresh_jobs = relevant[:SCRAPER_CONFIG.max_jobs_per_company]
        else:
            fresh_jobs = relevant

        jobs: list[NormalizedJob] = []
        for job in fresh_jobs:
            description = html_to_text(job.get("content"))
            combined_text = f"{job['title']} {description}"
            salary = parse_salary(description)

            jobs.append({
                "title": clean_text(job["title"]),
                "company": company["name"],
                "location": _location_name(job),
                "type": infer_job_type(combined_text),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": extract_tags(job["title"], description),
                "posted_at": sanitize_date(job.get("updated_at")),
                "source": "greenhouse",
                "source_url": job.get("absolute_url"),
                "url": job.get("absolute_url"),
                "logo": None,
                "external_id": f"gh-{company['id']}-{job.get('id')}",
            })
        return jobs
    except Exception as err:
        warn(f"[Greenhouse] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured Greenhouse board, `concurrent_fetches` companies at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    batch = SCRAPER_CONFIG.concurrent_fetches
    company_list = companies["greenhouse"]

    for i in range(0, len(company_list), batch):
        chunk = company_list[i:i + batch]
        results = await asyncio.gather(*(fetch_company_jobs(client, company) for company in chunk))
        for jobs in results:
            all_jobs.extend(jobs)

        if i + batch < len(company_list):
            await random_delay(200, 500)

    return ScraperResult(source="greenhouse", jobs=all_jobs, duration_ms=now_ms() - start)
