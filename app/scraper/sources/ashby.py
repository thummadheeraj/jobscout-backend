"""Ashby job boards. Port of sources/ashby.ts."""
from __future__ import annotations

import asyncio

import httpx

from ..companies_loader import CompanySlug, get_companies_for_scraping
from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import now_ms, parse_date_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, random_delay, warn

companies = get_companies_for_scraping()


async def fetch_company_jobs(client: httpx.AsyncClient, company: CompanySlug) -> list[NormalizedJob]:
    """Fresh, relevant jobs for one Ashby board; any failure yields an empty list."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company['id']}"

    try:
        res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=15000)

        if not res.is_success:
            log(f"[Ashby] {company['name']}: HTTP {res.status_code}", "verbose")
            return []

        data = res.json()
        if not data.get("jobs") or not isinstance(data["jobs"], list):
            return []

        all_fresh = [job for job in data["jobs"] if is_job_fresh(job.get("publishedAt"), SCRAPER_CONFIG.max_job_age_days)]
        # Newest first. An unparseable date sorts as 0 here; in JS it makes the comparator return NaN.
        all_fresh.sort(key=lambda job: parse_date_ms(job.get("publishedAt") or 0) or 0, reverse=True)

        # Pre-filter: drop non-tech and non-US/CA before normalization
        fresh_jobs = [
            job for job in all_fresh
            if is_technical_role(job.get("title")) and is_us_or_canada(job.get("location") or "Remote")
        ]

        log(f"[Ashby] {company['name']}: {len(fresh_jobs)} relevant / {len(all_fresh)} fresh / {len(data['jobs'])} total", "verbose")

        if SCRAPER_CONFIG.max_jobs_per_company > 0:
            fresh_jobs = fresh_jobs[:SCRAPER_CONFIG.max_jobs_per_company]

        jobs: list[NormalizedJob] = []
        for job in fresh_jobs:
            # The TS collapses whitespace and trims descriptionPlain inline, which is what clean_text does
            description = clean_text(job["descriptionPlain"]) if job.get("descriptionPlain") else html_to_text(job.get("descriptionHtml") or "")
            combined_text = f"{job['title']} {job.get('employmentType') or ''} {description}"
            salary = parse_salary(description)

            jobs.append({
                "title": clean_text(job["title"]),
                "company": company["name"],
                "location": job.get("location") or "Remote",
                "type": infer_job_type(combined_text),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": extract_tags(job["title"], description),
                "posted_at": sanitize_date(job.get("publishedAt")),
                "source": "ashby",
                "source_url": job.get("jobUrl"),
                "url": job.get("jobUrl"),
                "logo": None,
                "external_id": f"ashby-{company['id']}-{job.get('id')}",
            })
        return jobs
    except Exception as err:
        warn(f"[Ashby] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured Ashby board, `concurrent_fetches` companies at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    batch = SCRAPER_CONFIG.concurrent_fetches
    company_list = companies["ashby"]

    for i in range(0, len(company_list), batch):
        chunk = company_list[i:i + batch]
        results = await asyncio.gather(*(fetch_company_jobs(client, company) for company in chunk))
        for jobs in results:
            all_jobs.extend(jobs)

        if i + batch < len(company_list):
            await random_delay(300, 800)

    return ScraperResult(source="ashby", jobs=all_jobs, duration_ms=now_ms() - start)
