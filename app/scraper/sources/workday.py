"""Workday career sites. Port of sources/workday.ts."""
from __future__ import annotations

import math
import random

import httpx

from ..companies_loader import WorkdayCompany, get_companies_for_scraping
from ..config import SCRAPER_CONFIG
from ..filters import is_technical_role, is_us_or_canada
from ..jscompat import js_regex, ms_to_iso, now_iso, now_ms, parse_date_ms
from ..normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date
from ..types import NormalizedJob, ScraperResult
from ..utils import fetch, log, random_delay, warn


def ensure_leading_slash(path: str) -> str:
    return path if path.startswith("/") else f"/{path}"


# Workday API caps limit at 20 per request
WORKDAY_PAGE_SIZE = 20
WORKDAY_STALE_PAGE_LIMIT = 5
companies = get_companies_for_scraping()

_TODAY = js_regex(r"today", "i")
_DAYS_AGO = js_regex(r"(\d+)\+?\s*days?\s*ago", "i")


def parse_workday_date(posted_on: str | None) -> str:
    """Parse Workday's "Posted X Days Ago" / "Posted Today" / "Posted 30+ Days Ago"; anything else means now."""
    if not posted_on:
        return now_iso()

    if _TODAY.search(posted_on):
        return now_iso()

    days_match = _DAYS_AGO.search(posted_on)
    if days_match:
        days_ago = int(days_match.group(1))
        return ms_to_iso(now_ms() - days_ago * 86400000)

    return now_iso()


async def fetch_company_jobs(client: httpx.AsyncClient, company: WorkdayCompany) -> list[NormalizedJob]:
    """Fresh, relevant postings for one Workday site; any failure yields an empty list."""
    base_url = f"https://{company['subdomain']}.wd{company['instance']}.myworkdayjobs.com"
    api_url = f"{base_url}/wday/cxs/{company['subdomain']}/{company['site']}/jobs"
    dev_limit = SCRAPER_CONFIG.max_jobs_per_company

    all_postings: list[dict] = []
    server_total: float | None = math.inf
    consecutive_stale_pages = 0

    try:
        # Paginate through results (Workday caps at 20 per request)
        offset = 0
        while True:
            # In dev mode, stop at the per-company cap
            if dev_limit > 0 and len(all_postings) >= dev_limit:
                break

            res = await fetch(
                client,
                api_url,
                method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                json_body={"limit": WORKDAY_PAGE_SIZE, "offset": offset, "searchText": "", "appliedFacets": {}},
                timeout_ms=20000,
            )

            if not res.is_success:
                log(f"[Workday] {company['name']}: HTTP {res.status_code} at offset {offset}", "verbose")
                break

            data = res.json()
            postings = data.get("jobPostings")
            if not postings:
                break

            server_total = data.get("total")

            # Early termination: stop paginating after WORKDAY_STALE_PAGE_LIMIT entirely stale pages in a row
            fresh_count = sum(
                1 for job in postings
                if is_job_fresh(parse_workday_date(job.get("postedOn")), SCRAPER_CONFIG.max_job_age_days)
            )

            if fresh_count == 0:
                consecutive_stale_pages += 1
                if consecutive_stale_pages >= WORKDAY_STALE_PAGE_LIMIT:
                    log(f"[Workday] {company['name']}: {WORKDAY_STALE_PAGE_LIMIT} consecutive stale pages, stopping pagination", "verbose")
                    break
            else:
                consecutive_stale_pages = 0

            all_postings.extend(postings)

            log(f"[Workday] {company['name']}: page {offset // WORKDAY_PAGE_SIZE + 1} — {fresh_count}/{len(postings)} fresh ({server_total} total)", "verbose")

            # Stop once we've fetched everything the server has (a missing total never stops the loop, as in JS)
            if isinstance(server_total, (int, float)) and len(all_postings) >= server_total:
                break

            await random_delay(200, 500)
            offset += WORKDAY_PAGE_SIZE

        if not all_postings:
            return []

        # Filter by freshness, sort newest first
        all_fresh = [
            job for job in all_postings
            if is_job_fresh(parse_workday_date(job.get("postedOn")), SCRAPER_CONFIG.max_job_age_days)
        ]
        all_fresh.sort(key=lambda job: parse_date_ms(parse_workday_date(job.get("postedOn"))) or 0, reverse=True)

        # Pre-filter: drop non-tech and non-US/CA BEFORE fetching detail pages (saves HTTP calls)
        fresh_jobs = [
            job for job in all_fresh
            if is_technical_role(job.get("title")) and is_us_or_canada(job.get("locationsText") or "Not specified")
        ]

        log(f"[Workday] {company['name']}: {len(fresh_jobs)} relevant / {len(all_fresh)} fresh / {len(all_postings)} fetched", "verbose")

        jobs: list[NormalizedJob] = []

        for job in fresh_jobs:
            external_path = ensure_leading_slash(job["externalPath"]) if job.get("externalPath") else ""
            job_url = f"{base_url}/en-US/{company['site']}{external_path}" if external_path else base_url
            bullet_text = " ".join(job.get("bulletFields") or [])
            combined_text = f"{job.get('title') or ''} {bullet_text}"

            # Optionally fetch full description (with one retry on failure)
            description = ""
            if SCRAPER_CONFIG.content.fetch_descriptions and len(jobs) < SCRAPER_CONFIG.content.max_detail_fetches and external_path:
                detail_url = f"{base_url}/wday/cxs/{company['subdomain']}/{company['site']}{external_path}"
                for attempt in range(2):
                    try:
                        detail_res = await fetch(client, detail_url, headers={"Accept": "application/json"}, timeout_ms=10000)
                        if detail_res.is_success:
                            detail = detail_res.json()
                            description = html_to_text((detail.get("jobPostingInfo") or {}).get("jobDescription") or "")
                            if description:
                                break
                        else:
                            log(f"[Workday] {company['name']}: detail fetch HTTP {detail_res.status_code} for {job.get('title')} (attempt {attempt + 1})", "verbose")
                    except Exception as err:
                        log(f"[Workday] {company['name']}: detail fetch error for {job.get('title')} (attempt {attempt + 1}): {err}", "verbose")
                    if attempt == 0:
                        await random_delay(500, 1000)
                await random_delay(200, 500)

            salary = parse_salary(f"{bullet_text} {description}")

            jobs.append({
                "title": clean_text(job.get("title")),
                "company": company["name"],
                "location": job.get("locationsText") or "Not specified",
                "type": infer_job_type(f"{combined_text} {job.get('timeType') or ''}"),
                "experience_level": infer_experience_level(combined_text),
                "salary_min": salary["min"],
                "salary_max": salary["max"],
                "salary_currency": "USD",
                "description": description[:SCRAPER_CONFIG.content.max_description_length],
                "requirements": [],
                "tags": extract_tags(job.get("title"), description),
                "posted_at": sanitize_date(parse_workday_date(job.get("postedOn"))),
                "source": "workday",
                "source_url": job_url,
                "url": job_url,
                "logo": None,
                "external_id": f"wd-{company['subdomain']}-{job.get('externalPath') or job.get('title') or random.random()}",
            })

        return jobs
    except Exception as err:
        warn(f"[Workday] {company['name']} failed:", repr(err))
        return []


async def scrape(client: httpx.AsyncClient) -> ScraperResult:
    """Scrape every configured Workday site, one company at a time."""
    start = now_ms()
    all_jobs: list[NormalizedJob] = []

    # Workday endpoints are rate-sensitive: fetch sequentially
    for company in companies["workday"]:
        jobs = await fetch_company_jobs(client, company)
        all_jobs.extend(jobs)
        await random_delay(300, 800)

    return ScraperResult(source="workday", jobs=all_jobs, duration_ms=now_ms() - start)
