"""SmartRecruiters postings. Port of sources/smartrecruiters.ts."""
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

SR_PAGE_SIZE = 100
SR_STALE_PAGE_LIMIT = 3
companies = get_companies_for_scraping()


def format_location(loc: dict) -> str:
    """'Remote', or 'city, region, country' from whichever parts exist, or 'Not specified'."""
    if loc.get("remote"):
        return "Remote"
    parts = [part for part in (loc.get("city"), loc.get("region"), loc.get("country")) if part]
    return ", ".join(parts) or "Not specified"


def _label(value: dict | None) -> str:
    return (value or {}).get("label") or ""


async def fetch_company_jobs(client: httpx.AsyncClient, company: CompanySlug) -> list[NormalizedJob]:
    """Fresh, relevant postings for one SmartRecruiters company; any failure yields an empty list."""
    dev_limit = SCRAPER_CONFIG.max_jobs_per_company
    all_postings: list[dict] = []
    consecutive_stale_pages = 0

    try:
        # Paginate through results (SmartRecruiters returns max 100 per request)
        offset = 0
        while True:
            if dev_limit > 0 and len(all_postings) >= dev_limit:
                break

            url = f"https://api.smartrecruiters.com/v1/companies/{company['id']}/postings?limit={SR_PAGE_SIZE}&offset={offset}"

            res = await fetch(client, url, headers={"Accept": "application/json"}, timeout_ms=15000)

            if not res.is_success:
                log(f"[SmartRecruiters] {company['name']}: HTTP {res.status_code}", "verbose")
                break

            data = res.json()
            content = data.get("content")
            if not content or not isinstance(content, list):
                break

            # Early termination: stop paginating after SR_STALE_PAGE_LIMIT entirely stale pages in a row
            fresh_count = sum(1 for job in content if is_job_fresh(job.get("releasedDate"), SCRAPER_CONFIG.max_job_age_days))

            if fresh_count == 0:
                consecutive_stale_pages += 1
                if consecutive_stale_pages >= SR_STALE_PAGE_LIMIT:
                    log(f"[SmartRecruiters] {company['name']}: page entirely stale, stopping pagination", "verbose")
                    break
                await random_delay(200, 500)
                offset += SR_PAGE_SIZE
                continue
            consecutive_stale_pages = 0

            all_postings.extend(content)

            total_found = data.get("totalFound")
            log(f"[SmartRecruiters] {company['name']}: page {offset // SR_PAGE_SIZE + 1} — {fresh_count}/{len(content)} fresh ({total_found} total)", "verbose")

            # Stop once we've fetched everything (a missing totalFound never stops the loop, as in JS)
            if isinstance(total_found, (int, float)) and len(all_postings) >= total_found:
                break

            await random_delay(200, 500)
            offset += SR_PAGE_SIZE

        if not all_postings:
            return []

        all_fresh = [job for job in all_postings if is_job_fresh(job.get("releasedDate"), SCRAPER_CONFIG.max_job_age_days)]
        # Newest first. An unparseable date sorts as 0 here; in JS it makes the comparator return NaN.
        all_fresh.sort(key=lambda job: parse_date_ms(job.get("releasedDate") or 0) or 0, reverse=True)

        # Pre-filter: drop non-tech and non-US/CA BEFORE fetching descriptions (saves HTTP calls)
        fresh_jobs = [
            job for job in all_fresh
            if is_technical_role(job.get("name")) and is_us_or_canada(format_location(job["location"]))
        ]

        log(f"[SmartRecruiters] {company['name']}: {len(fresh_jobs)} relevant / {len(all_fresh)} fresh", "verbose")

        if dev_limit > 0:
            fresh_jobs = fresh_jobs[:dev_limit]

        results: list[NormalizedJob] = []
        details_fetched = 0

        for job in fresh_jobs:
            location = format_location(job["location"])
            apply_url = f"https://jobs.smartrecruiters.com/{company['id']}/{job.get('id')}"

            # Fetch full description from detail endpoint
            description = ""
            if SCRAPER_CONFIG.content.fetch_descriptions and details_fetched < SCRAPER_CONFIG.content.max_detail_fetches:
                try:
                    detail_url = f"https://api.smartrecruiters.com/v1/companies/{company['id']}/postings/{job.get('id')}"
                    detail_res = await fetch(client, detail_url, headers={"Accept": "application/json"}, timeout_ms=10000)
                    if detail_res.is_success:
                        detail = detail_res.json()
                        ad_sections = (detail.get("jobAd") or {}).get("sections") or {}
                        sections: list[str] = []
                        desc_html = (ad_sections.get("jobDescription") or {}).get("text")
                        qual_html = (ad_sections.get("qualifications") or {}).get("text")
                        addl_html = (ad_sections.get("additionalInformation") or {}).get("text")
                        if desc_html:
                            sections.append(html_to_text(desc_html))
                        if qual_html:
                            sections.append("Qualifications:\n" + html_to_text(qual_html))
                        if addl_html:
                            sections.append("Additional Information:\n" + html_to_text(addl_html))
                        description = "\n\n".join(sections)
                    details_fetched += 1
                    await random_delay(100, 300)
                except Exception:
                    pass  # Skip detail on error

            combined_text = f"{job['name']} {_label(job.get('typeOfEmployment'))} {_label(job.get('experienceLevel'))} {description}"
            salary = parse_salary(combined_text)

            results.append({
                "title": clean_text(job["name"]),
                "company": (job.get("company") or {}).get("name") or company["name"],
                "location": location,
                "type": infer_job_type(combined_text),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": extract_tags(job["name"], f"{_label(job.get('department'))} {description}"),
                "posted_at": sanitize_date(job.get("releasedDate")),
                "source": "smartrecruiters",
                "source_url": apply_url,
                "url": apply_url,
                "logo": None,
                "external_id": f"sr-{company['id']}-{job.get('id')}",
            })

        return results
    except Exception as err:
        warn(f"[SmartRecruiters] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured SmartRecruiters company, `concurrent_fetches` companies at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []
    batch = SCRAPER_CONFIG.concurrent_fetches
    company_list = companies["smartrecruiters"]

    for i in range(0, len(company_list), batch):
        chunk = company_list[i:i + batch]
        results = await asyncio.gather(*(fetch_company_jobs(client, company) for company in chunk))
        for jobs in results:
            all_jobs.extend(jobs)

        if i + batch < len(company_list):
            await random_delay(300, 800)

    return ScraperResult(source="smartrecruiters", jobs=all_jobs, duration_ms=now_ms() - start)
