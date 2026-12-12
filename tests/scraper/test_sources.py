"""Each source against a mocked API payload shaped like the real one, plus a failure case. No real network."""
from __future__ import annotations

import json

import httpx
import pytest

from app.scraper.config import SCRAPER_CONFIG
from app.scraper.jscompat import ms_to_iso, now_ms, parse_date_ms
from app.scraper.sources import arbeitnow, ashby, greenhouse, lever, remoteok, smartrecruiters, workable, workday
from app.scraper.types import ScraperResult

from .conftest import iso_ago

ACME = {"id": "acme", "name": "Acme"}
BROKEN = {"id": "broken", "name": "Broken Co"}


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


def is_recent(iso: str) -> bool:
    return iso.endswith("Z") and abs(parse_date_ms(iso) - now_ms()) < 5000


# ─── Greenhouse ───────────────────────────────────


def greenhouse_payload(fresh: str) -> dict:
    return {
        "jobs": [
            {
                "id": 4011,
                "title": "Senior Backend  Engineer",
                "location": {"name": "San Francisco, CA"},
                "content": "&lt;p&gt;Build APIs in Python &amp;amp; Go.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Salary: $150,000 - $190,000&lt;/li&gt;&lt;/ul&gt;",
                "updated_at": fresh,
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/4011",
                "departments": [{"name": "Engineering"}],
                "metadata": None,
            },
            {"id": 4012, "title": "Staff Engineer", "location": {"name": "Austin, TX"}, "content": "old", "updated_at": iso_ago(24 * 10), "absolute_url": "https://boards.greenhouse.io/acme/jobs/4012"},
            {"id": 4013, "title": "Account Executive", "location": {"name": "Austin, TX"}, "content": "sales", "updated_at": fresh, "absolute_url": "https://boards.greenhouse.io/acme/jobs/4013"},
            {"id": 4014, "title": "Data Engineer", "location": {"name": "Berlin, Germany"}, "content": "data", "updated_at": fresh, "absolute_url": "https://boards.greenhouse.io/acme/jobs/4014"},
        ],
        "meta": {"total": 4},
    }


async def test_greenhouse_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(greenhouse.companies, "greenhouse", [ACME])
    fresh = "2024-01-01T12:00:00-05:00"
    # Widen the freshness window so the fixed (offset-bearing) date counts as fresh and 1990 still does not
    monkeypatch.setattr(SCRAPER_CONFIG, "max_job_age_days", (now_ms() - parse_date_ms(fresh)) / 86_400_000 + 1)
    payload = greenhouse_payload(fresh)
    payload["jobs"][1]["updated_at"] = "1990-01-01T00:00:00Z"
    route = respx_mock.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").respond(json=payload)

    result = await greenhouse.scrape(client)

    assert route.calls.last.request.headers["accept"] == "application/json"
    assert result.source == "greenhouse" and result.error is None
    assert result.jobs == [
        {
            "title": "Senior Backend Engineer",
            "company": "Acme",
            "location": "San Francisco, CA",
            "type": "full-time",
            "experience_level": "senior",
            "salary_min": 150000,
            "salary_max": 190000,
            "salary_currency": "USD",
            "description": "Build APIs in Python & Go.\n\n• Salary: $150,000 - $190,000",
            "requirements": [],
            "tags": ["Python", "Go"],
            "posted_at": "2024-01-01T17:00:00.000Z",
            "source": "greenhouse",
            "source_url": "https://boards.greenhouse.io/acme/jobs/4011",
            "url": "https://boards.greenhouse.io/acme/jobs/4011",
            "logo": None,
            "external_id": "gh-acme-4011",
        }
    ]


async def test_greenhouse_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    monkeypatch.setitem(greenhouse.companies, "greenhouse", [BROKEN, {"id": "garbled", "name": "Garbled"}, ACME])
    respx_mock.get("https://boards-api.greenhouse.io/v1/boards/broken/jobs?content=true").respond(500)
    respx_mock.get("https://boards-api.greenhouse.io/v1/boards/garbled/jobs?content=true").respond(200, text="<html>not json")
    respx_mock.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").respond(json=greenhouse_payload(iso_ago(1)))

    result = await greenhouse.scrape(client)

    assert isinstance(result, ScraperResult) and result.error is None
    assert [j["external_id"] for j in result.jobs] == ["gh-acme-4011"]


# ─── Lever ────────────────────────────────────────


def lever_payload(created_ms: int) -> list:
    return [
        {
            "id": "a1b2c3d4-0000-4000-8000-000000000001",
            "text": "Junior Frontend Developer",
            "categories": {"commitment": "Part-time", "department": "Engineering", "location": "Toronto, ON", "team": "Web"},
            "description": "<div>ignored because descriptionPlain is present</div>",
            "descriptionPlain": "Build UIs in React.\n\nPay is $70k - $90k.",
            "lists": [
                {"text": "Requirements", "content": "<li>2+ years of React</li><li>Good CSS</li>"},
                {"text": "Perks", "content": "<li>Snacks</li>"},
            ],
            "hostedUrl": "https://jobs.lever.co/acme/a1b2c3d4-0000-4000-8000-000000000001",
            "applyUrl": "https://jobs.lever.co/acme/a1b2c3d4-0000-4000-8000-000000000001/apply",
            "createdAt": created_ms,
        },
        {
            "id": "a1b2c3d4-0000-4000-8000-000000000002",
            "text": "Office Manager",
            "categories": {"location": "Toronto, ON"},
            "description": "",
            "descriptionPlain": "Run the office.",
            "lists": [],
            "hostedUrl": "https://jobs.lever.co/acme/2",
            "applyUrl": "https://jobs.lever.co/acme/2/apply",
            "createdAt": created_ms,
        },
        {
            "id": "a1b2c3d4-0000-4000-8000-000000000003",
            "text": "Platform Engineer",
            "categories": {"location": "Toronto, ON"},
            "description": "",
            "descriptionPlain": "Old posting.",
            "lists": [],
            "hostedUrl": "https://jobs.lever.co/acme/3",
            "applyUrl": "https://jobs.lever.co/acme/3/apply",
            "createdAt": created_ms - 30 * 86_400_000,
        },
    ]


async def test_lever_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(lever.companies, "lever", [ACME])
    created_ms = now_ms() - 3_600_000
    respx_mock.get("https://api.lever.co/v0/postings/acme?mode=json").respond(json=lever_payload(created_ms))

    result = await lever.scrape(client)

    assert result.source == "lever" and result.error is None
    assert result.jobs == [
        {
            "title": "Junior Frontend Developer",
            "company": "Acme",
            "location": "Toronto, ON",
            "type": "part-time",  # from categories.commitment
            "experience_level": "entry",
            "salary_min": 70000,
            "salary_max": 90000,
            "salary_currency": "USD",
            "description": "Build UIs in React. Pay is $70k - $90k.",
            "requirements": ["2+ years of React", "Good CSS"],
            "tags": ["React"],
            "posted_at": ms_to_iso(created_ms),
            "source": "lever",
            "source_url": "https://jobs.lever.co/acme/a1b2c3d4-0000-4000-8000-000000000001",
            "url": "https://jobs.lever.co/acme/a1b2c3d4-0000-4000-8000-000000000001/apply",
            "logo": None,
            "external_id": "lever-acme-a1b2c3d4-0000-4000-8000-000000000001",
        }
    ]


async def test_lever_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    monkeypatch.setitem(lever.companies, "lever", [BROKEN, {"id": "notalist", "name": "Not A List"}, ACME])
    respx_mock.get("https://api.lever.co/v0/postings/broken?mode=json").respond(500)
    respx_mock.get("https://api.lever.co/v0/postings/notalist?mode=json").respond(json={"ok": False, "error": "Document not found"})
    respx_mock.get("https://api.lever.co/v0/postings/acme?mode=json").respond(json=lever_payload(now_ms()))

    result = await lever.scrape(client)

    assert result.error is None
    assert [j["title"] for j in result.jobs] == ["Junior Frontend Developer"]


# ─── Ashby ────────────────────────────────────────


def ashby_payload(published: str) -> dict:
    return {
        "apiVersion": "1",
        "jobs": [
            {
                "id": "f3a1c2d4-1111-4222-8333-444455556666",
                "title": "Engineering Manager, Platform",
                "location": "New York, NY",
                "departmentName": "Engineering",
                "employmentType": "FullTime",
                "publishedAt": published,
                "jobUrl": "https://jobs.ashbyhq.com/acme/f3a1c2d4-1111-4222-8333-444455556666",
                "descriptionHtml": "<p>Lead the <b>platform</b> team.</p><p>Kubernetes &amp; Terraform.</p>",
            },
            {
                "id": "0000",
                "title": "Software Engineer",
                "location": "London, UK",
                "employmentType": "FullTime",
                "publishedAt": published,
                "jobUrl": "https://jobs.ashbyhq.com/acme/0000",
                "descriptionPlain": "Outside US/CA.",
            },
        ],
    }


async def test_ashby_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(ashby.companies, "ashby", [ACME])
    published = iso_ago(2)
    respx_mock.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(json=ashby_payload(published))

    result = await ashby.scrape(client)

    assert result.source == "ashby" and result.error is None
    assert result.jobs == [
        {
            "title": "Engineering Manager, Platform",
            "company": "Acme",
            "location": "New York, NY",
            "type": "full-time",
            "experience_level": "lead",
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "USD",
            "description": "Lead the platform team.\n\nKubernetes & Terraform.",
            "requirements": [],
            "tags": ["Kubernetes", "Terraform"],
            "posted_at": published,
            "source": "ashby",
            "source_url": "https://jobs.ashbyhq.com/acme/f3a1c2d4-1111-4222-8333-444455556666",
            "url": "https://jobs.ashbyhq.com/acme/f3a1c2d4-1111-4222-8333-444455556666",
            "logo": None,
            "external_id": "ashby-acme-f3a1c2d4-1111-4222-8333-444455556666",
        }
    ]


async def test_ashby_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    monkeypatch.setitem(ashby.companies, "ashby", [BROKEN, ACME])
    respx_mock.get("https://api.ashbyhq.com/posting-api/job-board/broken").mock(side_effect=httpx.ConnectTimeout("timed out"))
    respx_mock.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(json=ashby_payload(iso_ago(1)))

    result = await ashby.scrape(client)

    assert result.error is None
    assert [j["title"] for j in result.jobs] == ["Engineering Manager, Platform"]


# ─── Workable ─────────────────────────────────────


def workable_payload() -> dict:
    return {
        "name": "Acme",
        "description": None,
        "jobs": [
            {
                "title": "DevOps Engineer",
                "shortcode": "A1B2C3D4E5",
                "department": "Infrastructure",
                "employment_type": "Full-time",
                "telecommuting": False,
                "url": "https://apply.workable.com/j/A1B2C3D4E5",
                "application_url": "https://apply.workable.com/j/A1B2C3D4E5/apply",
                "published_on": "2020-05-01",
                "created_at": "2020-04-28",
                "country": "United States",
                "city": "Denver",
                "state": "Colorado",
                "education": "Bachelor's Degree",
                "experience": "Mid-Senior level",
                "function": "Engineering",
                "industry": "Computer Software",
                "locations": [{"country": "United States", "city": "Denver", "region": "Colorado"}],
            },
            {
                "title": "QA Engineer",
                "shortcode": "REMOTE0001",
                "department": "Quality",
                "employment_type": "Full-time",
                "telecommuting": True,
                "url": "https://apply.workable.com/j/REMOTE0001",
                "application_url": "",
                "published_on": "2021-05-01",
                "created_at": "2021-04-28",
                "country": "",
                "city": "",
                "state": "",
                "education": "",
                "experience": "Entry level",
                "function": "Engineering",
                "industry": "",
                "locations": [],
            },
            {
                "title": "Sales Associate",
                "shortcode": "SALES00001",
                "telecommuting": False,
                "url": "https://apply.workable.com/j/SALES00001",
                "application_url": "https://apply.workable.com/j/SALES00001/apply",
                "published_on": "2022-05-01",
                "created_at": "2022-04-28",
                "country": "United States",
                "city": "Denver",
                "state": "Colorado",
            },
        ],
    }


async def test_workable_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(workable.companies, "workable", [ACME])
    respx_mock.get("https://apply.workable.com/api/v1/widget/accounts/acme").respond(json=workable_payload())
    detail = respx_mock.get("https://apply.workable.com/api/v2/accounts/acme/jobs/A1B2C3D4E5").respond(
        json={
            "description": "<p>Run our AWS infrastructure.</p>",
            "requirements": "<ul><li>Terraform</li></ul>",
            "benefits": "<p>Contract-to-hire, $130k - $150k</p>",
        }
    )
    failed_detail = respx_mock.get("https://apply.workable.com/api/v2/accounts/acme/jobs/REMOTE0001").respond(404)
    sales_detail = respx_mock.get("https://apply.workable.com/api/v2/accounts/acme/jobs/SALES00001").respond(json={})

    result = await workable.scrape(client)

    assert detail.called and failed_detail.called
    assert not sales_detail.called  # no detail fetch for jobs dropped by the pre-filter
    assert result.source == "workable" and result.error is None
    # sorted newest published_on first
    assert [j["external_id"] for j in result.jobs] == ["wb-acme-REMOTE0001", "wb-acme-A1B2C3D4E5"]
    remote_job, denver_job = result.jobs
    assert is_recent(denver_job.pop("posted_at")) and is_recent(remote_job.pop("posted_at"))  # ingestion time, not published_on
    assert denver_job == {
        "title": "DevOps Engineer",
        "company": "Acme",
        "location": "Denver, Colorado, United States",
        "type": "contract",
        "experience_level": "mid",
        "salary_min": 130000,
        "salary_max": 150000,
        "salary_currency": "USD",
        "description": "Run our AWS infrastructure.\n\n• Terraform\n\nContract-to-hire, $130k - $150k",
        "requirements": [],
        "tags": ["AWS", "Terraform", "DevOps"],
        "source": "workable",
        "source_url": "https://apply.workable.com/j/A1B2C3D4E5",
        "url": "https://apply.workable.com/j/A1B2C3D4E5/apply",
        "logo": None,
        "external_id": "wb-acme-A1B2C3D4E5",
    }
    assert remote_job == {
        "title": "QA Engineer",
        "company": "Acme",
        "location": "Remote",
        "type": "remote",
        "experience_level": "entry",
        "salary_min": None,
        "salary_max": None,
        "salary_currency": "USD",
        "description": "Quality | Engineering | Entry level",  # fallback when the detail fetch fails
        "requirements": [],
        "tags": [],
        "source": "workable",
        "source_url": "https://apply.workable.com/j/REMOTE0001",
        "url": "https://apply.workable.com/j/REMOTE0001",
        "logo": None,
        "external_id": "wb-acme-REMOTE0001",
    }


async def test_workable_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    monkeypatch.setitem(workable.companies, "workable", [BROKEN, {"id": "garbled", "name": "Garbled"}])
    respx_mock.get("https://apply.workable.com/api/v1/widget/accounts/broken").respond(500)
    respx_mock.get("https://apply.workable.com/api/v1/widget/accounts/garbled").respond(200, text="{not json")

    result = await workable.scrape(client)

    assert isinstance(result, ScraperResult)
    assert result.jobs == [] and result.error is None


# ─── SmartRecruiters ──────────────────────────────

SR_LIST = "https://api.smartrecruiters.com/v1/companies/Acme1/postings"
SR_COMPANY = {"id": "Acme1", "name": "Acme"}


def sr_posting(posting_id: str, name: str, released: str, **location) -> dict:
    return {
        "id": posting_id,
        "name": name,
        "uuid": f"uuid-{posting_id}",
        "refNumber": f"REF{posting_id}",
        "company": {"identifier": "Acme1", "name": "Acme Corporation"},
        "releasedDate": released,
        "location": location,
        "department": {"id": "1", "label": "Design"},
        "experienceLevel": {"id": "mid_senior_level", "label": "Mid-Senior Level"},
        "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
        "ref": f"https://api.smartrecruiters.com/v1/companies/Acme1/postings/{posting_id}",
    }


async def test_smartrecruiters_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(smartrecruiters.companies, "smartrecruiters", [SR_COMPANY])
    released = iso_ago(3)
    listing = respx_mock.get(f"{SR_LIST}?limit=100&offset=0").respond(
        json={
            "offset": 0,
            "limit": 100,
            "totalFound": 3,
            "content": [
                sr_posting("744000011", "Principal Product Designer", released, city="Chicago", region="IL", country="us", remote=False),
                sr_posting("744000012", "Software Engineer", released, city="Kraków", country="pl", remote=False),
                sr_posting("744000013", "Machine Learning Engineer", iso_ago(24 * 20), city="Chicago", region="IL", country="us"),
            ],
        }
    )
    detail = respx_mock.get(f"{SR_LIST}/744000011").respond(
        json={
            "id": "744000011",
            "jobAd": {
                "sections": {
                    "companyDescription": {"title": "Company Description", "text": "<p>ignored</p>"},
                    "jobDescription": {"title": "Job Description", "text": "<p>Own our Figma design system.</p>"},
                    "qualifications": {"title": "Qualifications", "text": "<ul><li>8 years in product design</li></ul>"},
                    "additionalInformation": {"title": "Additional Information", "text": "<p>Salary range: $160,000 - $210,000</p>"},
                }
            },
        }
    )

    result = await smartrecruiters.scrape(client)

    assert listing.call_count == 1 and detail.call_count == 1
    assert result.source == "smartrecruiters" and result.error is None
    assert result.jobs == [
        {
            "title": "Principal Product Designer",
            "company": "Acme Corporation",  # the posting's own company name wins over the configured one
            "location": "Chicago, IL, us",
            "type": "full-time",
            "experience_level": "senior",
            "salary_min": 160000,
            "salary_max": 210000,
            "salary_currency": "USD",
            "description": (
                "Own our Figma design system.\n\n"
                "Qualifications:\n• 8 years in product design\n\n"
                "Additional Information:\nSalary range: $160,000 - $210,000"
            ),
            "requirements": [],
            "tags": ["Figma", "Design", "Product"],
            "posted_at": released,
            "source": "smartrecruiters",
            "source_url": "https://jobs.smartrecruiters.com/Acme1/744000011",
            "url": "https://jobs.smartrecruiters.com/Acme1/744000011",
            "logo": None,
            "external_id": "sr-Acme1-744000011",
        }
    ]


async def test_smartrecruiters_paginates_until_total_found(respx_mock, monkeypatch, client):
    monkeypatch.setitem(smartrecruiters.companies, "smartrecruiters", [SR_COMPANY])
    monkeypatch.setattr(SCRAPER_CONFIG.content, "fetch_descriptions", False)
    released = iso_ago(1)
    page1 = respx_mock.get(f"{SR_LIST}?limit=100&offset=0").respond(
        json={"totalFound": 2, "content": [sr_posting("1", "Data Engineer", released, remote=True)]}
    )
    page2 = respx_mock.get(f"{SR_LIST}?limit=100&offset=100").respond(
        json={"totalFound": 2, "content": [sr_posting("2", "QA Engineer", released, remote=True)]}
    )

    result = await smartrecruiters.scrape(client)

    assert page1.call_count == 1 and page2.call_count == 1
    assert sorted(j["external_id"] for j in result.jobs) == ["sr-Acme1-1", "sr-Acme1-2"]
    assert {j["location"] for j in result.jobs} == {"Remote"}
    assert {j["description"] for j in result.jobs} == {""}


async def test_smartrecruiters_stops_after_three_stale_pages(respx_mock, monkeypatch, client):
    monkeypatch.setitem(smartrecruiters.companies, "smartrecruiters", [SR_COMPANY])
    stale = {"totalFound": 1000, "content": [sr_posting("9", "Data Engineer", iso_ago(24 * 30), remote=True)]}
    route = respx_mock.get(url__startswith=SR_LIST).respond(json=stale)

    result = await smartrecruiters.scrape(client)

    assert route.call_count == 3
    assert [str(call.request.url.params["offset"]) for call in route.calls] == ["0", "100", "200"]
    assert result.jobs == []


async def test_smartrecruiters_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    monkeypatch.setitem(smartrecruiters.companies, "smartrecruiters", [{"id": "Broken", "name": "Broken"}, {"id": "Garbled", "name": "Garbled"}])
    respx_mock.get("https://api.smartrecruiters.com/v1/companies/Broken/postings?limit=100&offset=0").respond(500)
    respx_mock.get("https://api.smartrecruiters.com/v1/companies/Garbled/postings?limit=100&offset=0").respond(200, text="oops")

    result = await smartrecruiters.scrape(client)

    assert isinstance(result, ScraperResult)
    assert result.jobs == [] and result.error is None


# ─── Workday ──────────────────────────────────────

WD_COMPANY = {"name": "Acme", "subdomain": "acme", "instance": 5, "site": "External"}
WD_BASE = "https://acme.wd5.myworkdayjobs.com"
WD_JOBS = f"{WD_BASE}/wday/cxs/acme/External/jobs"
WD_PATH = "/job/Austin-TX/Staff-Site-Reliability-Engineer_R-1234"


def workday_payload() -> dict:
    return {
        "total": 3,
        "jobPostings": [
            {
                "title": "Staff Site Reliability Engineer",
                "externalPath": WD_PATH,
                "locationsText": "Austin, TX",
                "postedOn": "Posted Today",
                "bulletFields": ["R-1234"],
                "timeType": "Part time",
            },
            {
                "title": "Software Engineer",
                "externalPath": "/job/Austin-TX/Software-Engineer_R-1000",
                "locationsText": "Austin, TX",
                "postedOn": "Posted 30+ Days Ago",
                "bulletFields": ["R-1000"],
            },
            {
                "title": "Recruiter",
                "externalPath": "/job/Austin-TX/Recruiter_R-1001",
                "locationsText": "Austin, TX",
                "postedOn": "Posted Yesterday",
                "bulletFields": ["R-1001"],
            },
        ],
    }


async def test_workday_normalizes_jobs(respx_mock, monkeypatch, client):
    monkeypatch.setitem(workday.companies, "workday", [WD_COMPANY])
    listing = respx_mock.post(WD_JOBS).respond(json=workday_payload())
    detail = respx_mock.get(f"{WD_BASE}/wday/cxs/acme/External{WD_PATH}").respond(
        json={"jobPostingInfo": {"jobDescription": "<p>Keep Kubernetes clusters healthy.</p><p>$180,000 - $220,000</p>", "timeType": "Part time"}}
    )

    result = await workday.scrape(client)

    assert listing.call_count == 1  # total reached after one page
    request = listing.calls.last.request
    assert json.loads(request.content) == {"limit": 20, "offset": 0, "searchText": "", "appliedFacets": {}}
    assert request.headers["content-type"] == "application/json" and request.headers["accept"] == "application/json"
    assert detail.call_count == 1
    assert result.source == "workday" and result.error is None
    (job,) = result.jobs
    assert is_recent(job.pop("posted_at"))  # "Posted Today"
    assert job == {
        "title": "Staff Site Reliability Engineer",
        "company": "Acme",
        "location": "Austin, TX",
        "type": "part-time",  # from timeType
        "experience_level": "senior",
        "salary_min": 180000,
        "salary_max": 220000,
        "salary_currency": "USD",
        "description": "Keep Kubernetes clusters healthy.\n\n$180,000 - $220,000",
        "requirements": [],
        "tags": ["Kubernetes"],
        "source": "workday",
        "source_url": f"{WD_BASE}/en-US/External{WD_PATH}",
        "url": f"{WD_BASE}/en-US/External{WD_PATH}",
        "logo": None,
        "external_id": f"wd-acme-{WD_PATH}",
    }


async def test_workday_retries_a_failed_detail_fetch_once(respx_mock, monkeypatch, client):
    monkeypatch.setitem(workday.companies, "workday", [WD_COMPANY])
    respx_mock.post(WD_JOBS).respond(json=workday_payload())
    detail = respx_mock.get(f"{WD_BASE}/wday/cxs/acme/External{WD_PATH}").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json={"jobPostingInfo": {"jobDescription": "<p>Second try.</p>"}})]
    )

    result = await workday.scrape(client)

    assert detail.call_count == 2
    assert result.jobs[0]["description"] == "Second try."


@pytest.mark.parametrize(
    "posted_on, days_ago",
    [("Posted Today", 0), ("Posted 3 Days Ago", 3), ("Posted 30+ Days Ago", 30), ("Posted 1 Day Ago", 1), ("Posted Yesterday", 0), ("", 0), (None, 0)],
)
def test_parse_workday_date(posted_on, days_ago):
    parsed = parse_date_ms(workday.parse_workday_date(posted_on))
    assert abs(parsed - (now_ms() - days_ago * 86_400_000)) < 5000


async def test_workday_failed_company_is_skipped_not_raised(respx_mock, monkeypatch, client):
    garbled = {"name": "Garbled", "subdomain": "garbled", "instance": 1, "site": "Careers"}
    monkeypatch.setitem(workday.companies, "workday", [WD_COMPANY, garbled])
    respx_mock.post(WD_JOBS).respond(500)
    respx_mock.post("https://garbled.wd1.myworkdayjobs.com/wday/cxs/garbled/Careers/jobs").respond(200, text="<html>")

    result = await workday.scrape(client)

    assert isinstance(result, ScraperResult)
    assert result.jobs == [] and result.error is None


# ─── RemoteOK ─────────────────────────────────────


def remoteok_payload(date: str) -> list:
    return [
        {"last_updated": 1700000000, "legal": "API Terms of Service: please link back to Remote OK."},
        {
            "slug": "remote-senior-python-developer-acme-1093001",
            "id": "1093001",
            "epoch": 1700000000,
            "date": date,
            "company": "Acme ",
            "company_logo": "https://remoteok.com/assets/img/jobs/acme.png",
            "position": "Senior Python Developer",
            "tags": ["python", "django", "backend"],
            "logo": "https://remoteok.com/assets/img/jobs/acme-small.png",
            "description": "<p>Work on our API.</p>",
            "location": "",
            "salary_min": 90000,
            "salary_max": 0,
            "apply_url": "https://remoteok.com/remote-jobs/1093001/apply",
            "url": "https://remoteok.com/remote-jobs/remote-senior-python-developer-acme-1093001",
        },
        {
            "slug": "remote-backend-engineer-globex-1093002",
            "id": "1093002",
            "date": date,
            "company": "Globex",
            "position": "Backend Engineer",
            "tags": [],
            "description": "<p>Go services. Pays $100k - $120k.</p>",
            "location": "Worldwide",
            "salary_min": 0,
            "salary_max": 0,
        },
        {"slug": "x", "id": "1093003", "date": date, "company": "Initech", "position": "Customer Support Agent", "tags": ["support"], "description": "", "location": ""},
    ]


async def test_remoteok_normalizes_jobs(respx_mock, client):
    date = iso_ago(5)
    route = respx_mock.get("https://remoteok.com/api").respond(json=remoteok_payload(date))

    result = await remoteok.scrape(client)

    headers = route.calls.last.request.headers
    assert headers["user-agent"] == "JobNudge/1.0" and headers["accept"] == "application/json"
    assert result.source == "remoteok" and result.error is None
    # "Worldwide" is not a US/CA location and "Customer Support Agent" is not technical: only one job remains
    assert result.jobs == [
        {
            "title": "Senior Python Developer",
            "company": "Acme",
            "location": "Remote",
            "type": "remote",
            "experience_level": "senior",
            "salary_min": 90000,
            "salary_max": None,  # 0 becomes null
            "salary_currency": "USD",
            "description": "Work on our API.",
            "requirements": [],
            "tags": ["python", "django", "backend"],
            "posted_at": date,
            "source": "remoteok",
            "source_url": "https://remoteok.com/remote-jobs/remote-senior-python-developer-acme-1093001",
            "url": "https://remoteok.com/remote-jobs/1093001/apply",
            "logo": "https://remoteok.com/assets/img/jobs/acme.png",
            "external_id": "rok-1093001",
        }
    ]


async def test_remoteok_fallbacks_for_missing_fields(respx_mock, client):
    payload = remoteok_payload(iso_ago(5))
    payload[2]["location"] = "Remote, USA"
    respx_mock.get("https://remoteok.com/api").respond(json=payload)

    result = await remoteok.scrape(client)

    job = next(j for j in result.jobs if j["external_id"] == "rok-1093002")
    assert (job["salary_min"], job["salary_max"]) == (100000, 120000)  # parsed from the description
    assert job["tags"] == ["Go"]  # extracted, since the feed gave none
    assert job["source_url"] == job["url"] == "https://remoteok.com/remote-jobs/remote-backend-engineer-globex-1093002"
    assert job["logo"] is None


async def test_remoteok_http_500_returns_error_result(respx_mock, client):
    respx_mock.get("https://remoteok.com/api").respond(500)

    result = await remoteok.scrape(client)

    assert result.jobs == [] and result.error == "HTTP 500"


@pytest.mark.parametrize("body", ["<html>Just a moment...</html>", '{"error": "rate limited"}'])
async def test_remoteok_malformed_payload_returns_error_result(respx_mock, client, body):
    respx_mock.get("https://remoteok.com/api").respond(200, text=body)

    result = await remoteok.scrape(client)

    assert result.jobs == [] and result.error


# ─── Arbeitnow ────────────────────────────────────

ARBEITNOW = "https://www.arbeitnow.com/api/job-board-api"


def arbeitnow_job(slug: str, title: str, location: str, created: int, remote: bool = False, tags: list | None = None) -> dict:
    return {
        "slug": slug,
        "company_name": "Acme GmbH",
        "title": title,
        "description": "<p>We build data pipelines in <strong>Python</strong>.</p>\n<h2>Tasks</h2>\n<ul>\n<li>Ship code</li>\n</ul>",
        "remote": remote,
        "url": f"https://www.arbeitnow.com/jobs/companies/acme/{slug}",
        "tags": ["Software Development"] if tags is None else tags,
        "job_types": ["berufserfahren", "contract"],
        "location": location,
        "created_at": created,
    }


async def test_arbeitnow_normalizes_jobs_across_pages(respx_mock, client):
    created = (now_ms() - 3_600_000) // 1000
    page1 = respx_mock.get(f"{ARBEITNOW}?page=1").respond(
        json={
            "data": [
                arbeitnow_job("data-engineer-boston-1", "Data Engineer (m/w/d)", "Boston, MA", created),
                arbeitnow_job("data-engineer-berlin-2", "Data Engineer (m/w/d)", "Berlin", created),
                arbeitnow_job("old-engineer-3", "Data Engineer", "Boston, MA", created - 30 * 86400),
            ],
            "links": {"first": f"{ARBEITNOW}?page=1", "last": None, "prev": None, "next": f"{ARBEITNOW}?page=2"},
            "meta": {"current_page": 1, "from": 1, "path": ARBEITNOW, "per_page": 100, "to": 100, "last_page": 2},
        }
    )
    page2 = respx_mock.get(f"{ARBEITNOW}?page=2").respond(
        json={
            "data": [arbeitnow_job("ml-engineer-remote-4", "Machine Learning Engineer", "", created, remote=True, tags=[])],
            "links": {"first": f"{ARBEITNOW}?page=1", "last": None, "prev": f"{ARBEITNOW}?page=1", "next": f"{ARBEITNOW}?page=3"},
            "meta": {"current_page": 2, "last_page": 2},
        }
    )

    result = await arbeitnow.scrape(client)

    assert page1.call_count == 1 and page2.call_count == 1  # stops at meta.last_page
    assert page1.calls.last.request.headers["user-agent"] == "JobNudge/1.0"
    assert result.source == "arbeitnow" and result.error is None
    description = "We build data pipelines in Python .\n\nTasks\n\n• Ship code"
    assert result.jobs == [
        {
            "title": "Data Engineer (m/w/d)",
            "company": "Acme GmbH",
            "location": "Boston, MA",
            "type": "contract",  # from job_types
            "experience_level": "mid",
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "EUR",
            "description": description,
            "requirements": [],
            "tags": ["Software Development"],
            "posted_at": ms_to_iso(created * 1000),
            "source": "arbeitnow",
            "source_url": "https://www.arbeitnow.com/jobs/companies/acme/data-engineer-boston-1",
            "url": "https://www.arbeitnow.com/jobs/companies/acme/data-engineer-boston-1",
            "logo": None,
            "external_id": "anow-data-engineer-boston-1",
        },
        {
            "title": "Machine Learning Engineer",
            "company": "Acme GmbH",
            "location": "Remote",
            "type": "remote",
            "experience_level": "mid",
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "EUR",
            "description": description,
            "requirements": [],
            "tags": ["Python", "Machine Learning"],  # extracted, since the feed gave none
            "posted_at": ms_to_iso(created * 1000),
            "source": "arbeitnow",
            "source_url": "https://www.arbeitnow.com/jobs/companies/acme/ml-engineer-remote-4",
            "url": "https://www.arbeitnow.com/jobs/companies/acme/ml-engineer-remote-4",
            "logo": None,
            "external_id": "anow-ml-engineer-remote-4",
        },
    ]


async def test_arbeitnow_malformed_json_returns_error_result(respx_mock, client):
    respx_mock.get(f"{ARBEITNOW}?page=1").respond(200, text="<html>Service Unavailable</html>")

    result = await arbeitnow.scrape(client)

    assert result.jobs == [] and result.error


async def test_arbeitnow_error_on_later_page_keeps_earlier_jobs(respx_mock, client):
    created = now_ms() // 1000
    respx_mock.get(f"{ARBEITNOW}?page=1").respond(
        json={"data": [arbeitnow_job("a-1", "Data Engineer", "Boston, MA", created)], "links": {"next": "x"}, "meta": {"last_page": 3}}
    )
    respx_mock.get(f"{ARBEITNOW}?page=2").mock(side_effect=httpx.ReadTimeout("read timed out"))

    result = await arbeitnow.scrape(client)

    assert [j["external_id"] for j in result.jobs] == ["anow-a-1"]
    assert result.error == "read timed out"


async def test_arbeitnow_http_500_stops_without_raising(respx_mock, client):
    respx_mock.get(f"{ARBEITNOW}?page=1").respond(500)

    result = await arbeitnow.scrape(client)

    # As in the TS, a non-OK page just ends pagination: no jobs and no error message.
    assert result.jobs == [] and result.error is None
