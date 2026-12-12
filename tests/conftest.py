from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.plans import StaticPlans
from app.store.memory import MemoryJobStore

RESUME = """Priya Sharma
priya@example.com | +1 555 010 2000 | Austin, TX

SUMMARY
Backend engineer with 6 years building payment systems.

SKILLS
Go, SQL, Python, AWS, Docker

EXPERIENCE
Backend Engineer, Acme Corp (2021 - Present)
- Mentored 3 junior engineers
- Built payment APIs in Python handling 2M requests a day
- Cut p95 latency by 38% with caching on AWS

Software Engineer, Beta Labs (2018 - 2021)
- Migrated 12 services to Docker
- Wrote SQL reports for the finance team

EDUCATION
B.S. Computer Science, UT Austin, 2018

PROJECTS
Resume Matcher - open-source ATS scorer
"""

JOB = (
    "We are hiring a backend engineer. Python and AWS required, plus Kubernetes and Kafka. "
    "You will build Python services on AWS. Strong communication. Kubernetes experience is a must."
)


def iso(hours_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def job_row(n: int, **over) -> dict:
    row = {
        "id": f"job-{n}",
        "title": f"Engineer {n}",
        "company": "Acme",
        "location": "Remote",
        "type": "full-time",
        "experience_level": "mid",
        "salary_min": None,
        "salary_max": None,
        "salary_currency": "USD",
        "description": "Build things.",
        "requirements": [],
        "tags": [],
        "posted_at": iso(n),
        "source": "greenhouse",
        "source_url": f"https://example.com/{n}",
        "url": f"https://example.com/{n}",
        "logo": None,
        "dedup_hash": f"hash-{n}",
        "external_id": str(n),
        "is_active": True,
    }
    row.update(over)
    return row


@pytest.fixture
def resume_text() -> str:
    return RESUME


@pytest.fixture
def job_text() -> str:
    return JOB


@pytest.fixture
def store() -> MemoryJobStore:
    return MemoryJobStore()


def make_client(store=None, plans=None, **settings) -> TestClient:
    cfg = Settings(**{"auth_mode": "dev", "service_api_key": "", **settings})
    app = create_app(cfg, jobs_store=store or MemoryJobStore(), plans=plans or StaticPlans("pro"))
    return TestClient(app)


@pytest.fixture
def pro(store) -> TestClient:
    return make_client(store, StaticPlans("pro"))


@pytest.fixture
def free(store) -> TestClient:
    return make_client(store, StaticPlans("free"))
