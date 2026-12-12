"""Workable job widgets. Port of sources/workable.ts."""
from __future__ import annotations

import asyncio

import httpx

from ..companies_loader import CompanySlug, get_companies_for_scraping
from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import now_iso, now_ms, parse_date_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, parse_salary
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, random_delay, warn

companies = get_companies_for_scraping()


async def fetch_job_description(client: httpx.AsyncClient, company_id: str, shortcode: str) -> str:
    """Description + requirements + benefits of one job as plain text; '' on any failure."""
    url = f"https://apply.workable.com/api/v2/accounts/{company_id}/jobs/{shortcode}"
    try:
        res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=10000)
        if not res.is_success:
            return ""
        data = res.json()
        parts = [part for part in (data.get("description"), data.get("requirements"), data.get("benefits")) if part]
        return html_to_text("\n".join(parts))
    except Exception:
        return ""


def _location(job: dict) -> str:
    location_parts = [part for part in (job.get("city"), job.get("state"), job.get("country")) if part]
    if location_parts:
        return ", ".join(location_parts)
    return "Remote" if job.get("telecommuting") else "Unknown"


async def fetch_company_jobs(client: httpx.AsyncClient, company: CompanySlug) -> list[NormalizedJob]:
    """Relevant open jobs for one Workable account; any failure yields an empty list."""
    url = f"https://apply.workable.com/api/v1/widget/accounts/{company['id']}"

    try:
        res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=15000)

        if not res.is_success:
            return []

        data = res.json()
        if not data.get("jobs") or not isinstance(data["jobs"], list):
            return []

        # Workable widget API only returns active/open jobs, so no freshness filter is needed.
        # Newest first. An unparseable date sorts as 0 here; in JS it makes the comparator return NaN.
        all_active = sorted(
            data["jobs"],
            key=lambda job: parse_date_ms(job.get("published_on") or job.get("created_at") or 0) or 0,
            reverse=True,
        )

        # Pre-filter: drop non-tech and non-US/CA jobs BEFORE fetching descriptions (saves HTTP calls)
        active_jobs = [job for job in all_active if is_technical_role(job.get("title")) and is_us_or_canada(_location(job))]

        log(f"[Workable] {company['name']}: {len(active_jobs)} relevant / {len(all_active)} active jobs", "verbose")

        if SCRAPER_CONFIG.max_jobs_per_company > 0:
            active_jobs = active_jobs[:SCRAPER_CONFIG.max_jobs_per_company]

        # Fetch descriptions in batches (only for pre-filtered relevant jobs)
        detail_batch = SCRAPER_CONFIG.concurrent_fetches
        max_details = SCRAPER_CONFIG.content.max_detail_fetches
        jobs_to_fetch = active_jobs[:max_details] if SCRAPER_CONFIG.content.fetch_descriptions else []

        descriptions: dict[str, str] = {}
        for i in range(0, len(jobs_to_fetch), detail_batch):
            chunk = jobs_to_fetch[i:i + detail_batch]
            results = await asyncio.gather(*(fetch_job_description(client, company["id"], job.get("shortcode")) for job in chunk))
            for job, desc in zip(chunk, results):
                descriptions[job.get("shortcode")] = desc
            if i + detail_batch < len(jobs_to_fetch):
                await random_delay(100, 300)

        if jobs_to_fetch:
            log(f"[Workable] {company['name']}: fetched {len(descriptions)} descriptions", "verbose")

        jobs: list[NormalizedJob] = []
        for job in active_jobs:
            description = descriptions.get(job.get("shortcode")) or " | ".join(
                part
                for part in (job.get("department"), job.get("function"), job.get("industry"), job.get("education"), job.get("experience"))
                if part
            )
            location = _location(job)
            combined_text = f"{job['title']} {description}"
            salary = parse_salary(description)

            jobs.append({
                "title": clean_text(job["title"]),
                "company": company["name"],
                "location": location,
                "type": "remote" if job.get("telecommuting") else infer_job_type(combined_text),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": extract_tags(job["title"], description),
                # Use ingestion time: Workable only returns active jobs but published_on can be old
                "posted_at": now_iso(),
                "source": "workable",
                "source_url": job.get("url") or job.get("application_url"),
                "url": job.get("application_url") or job.get("url"),
                "logo": None,
                "external_id": f"wb-{company['id']}-{job.get('shortcode')}",
            })
        return jobs
    except Exception as err:
        warn(f"[Workable] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured Workable account, `concurrent_fetches` companies at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    batch = SCRAPER_CONFIG.concurrent_fetches
    company_list = companies["workable"]

    for i in range(0, len(company_list), batch):
        chunk = company_list[i:i + batch]
        results = await asyncio.gather(*(fetch_company_jobs(client, company) for company in chunk))
        for jobs in results:
            all_jobs.extend(jobs)

        if i + batch < len(company_list):
            await random_delay(200, 500)

    return ScraperResult(source="workable", jobs=all_jobs, duration_ms=now_ms() - start)
