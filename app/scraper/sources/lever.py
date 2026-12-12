"""Lever postings. Port of sources/lever.ts."""
from __future__ import annotations

import asyncio

import httpx

from ..companies_loader import CompanySlug, get_companies_for_scraping
from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import js_regex, js_trim, ms_to_iso, now_iso, now_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, random_delay, warn

companies = get_companies_for_scraping()

_REQUIREMENT_LIST = js_regex(r"requirement|qualification|experience", "i")
_ANY_TAG = js_regex(r"<[^>]*>")


def _created_iso(job: dict) -> str | None:
    """createdAt (epoch ms) as an ISO string, or None when it is missing or 0."""
    return ms_to_iso(job["createdAt"]) if job.get("createdAt") else None


async def fetch_company_jobs(client: httpx.AsyncClient, company: CompanySlug) -> list[NormalizedJob]:
    """Fresh, relevant postings for one Lever company; any failure yields an empty list."""
    url = f"https://api.lever.co/v0/postings/{company['id']}?mode=json"

    try:
        res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=15000)

        if not res.is_success:
            return []

        data = res.json()
        if not isinstance(data, list):
            return []

        all_fresh = [job for job in data if is_job_fresh(_created_iso(job) or now_iso(), SCRAPER_CONFIG.max_job_age_days)]
        all_fresh.sort(key=lambda job: job.get("createdAt") or 0, reverse=True)

        # Pre-filter: drop non-tech and non-US/CA before normalization
        fresh_jobs = [
            job for job in all_fresh
            if is_technical_role(job.get("text")) and is_us_or_canada(job["categories"].get("location") or "Remote")
        ]

        log(f"[Lever] {company['name']}: {len(fresh_jobs)} relevant / {len(all_fresh)} fresh / {len(data)} total", "verbose")

        if SCRAPER_CONFIG.max_jobs_per_company > 0:
            fresh_jobs = fresh_jobs[:SCRAPER_CONFIG.max_jobs_per_company]

        jobs: list[NormalizedJob] = []
        for job in fresh_jobs:
            categories = job["categories"]
            description = clean_text(job["descriptionPlain"]) if job.get("descriptionPlain") else html_to_text(job.get("description"))
            combined_text = f"{job.get('text') or ''} {categories.get('commitment') or ''} {description}"
            salary = parse_salary(description)

            requirements: list[str] = []
            for section in job.get("lists") or []:
                if _REQUIREMENT_LIST.search(section["text"]):
                    items = [js_trim(s) for s in _ANY_TAG.sub("\n", section["content"]).split("\n")]
                    requirements.extend(item for item in items if item)

            jobs.append({
                "title": clean_text(job.get("text")),
                "company": company["name"],
                "location": categories.get("location") or "Remote",
                "type": infer_job_type(combined_text),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": requirements[:10],
                "tags": extract_tags(job.get("text"), description),
                "posted_at": sanitize_date(_created_iso(job)),
                "source": "lever",
                "source_url": job.get("hostedUrl"),
                "url": job.get("applyUrl") or job.get("hostedUrl"),
                "logo": None,
                "external_id": f"lever-{company['id']}-{job.get('id')}",
            })
        return jobs
    except Exception as err:
        warn(f"[Lever] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured Lever company, `concurrent_fetches` companies at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    batch = SCRAPER_CONFIG.concurrent_fetches
    company_list = companies["lever"]

    for i in range(0, len(company_list), batch):
        chunk = company_list[i:i + batch]
        results = await asyncio.gather(*(fetch_company_jobs(client, company) for company in chunk))
        for jobs in results:
            all_jobs.extend(jobs)

        if i + batch < len(company_list):
            await random_delay(200, 500)

    return ScraperResult(source="lever", jobs=all_jobs, duration_ms=now_ms() - start)
