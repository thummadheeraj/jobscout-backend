"""Shared fixtures: no real sleeping, no files written outside tmp, no Discord webhook, no real network."""
from __future__ import annotations

import pytest

from app.scraper import utils
from app.scraper.jscompat import ms_to_iso, now_ms


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(utils, "_sleep", no_sleep)
    monkeypatch.setattr(utils, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)


def iso_ago(hours: float) -> str:
    """An ISO timestamp `hours` before now, in the format JS toISOString produces."""
    return ms_to_iso(now_ms() - int(hours * 3_600_000))


def make_job(title: str = "Software Engineer", company: str = "Acme", location: str = "Austin, TX", **overrides) -> dict:
    """A NormalizedJob with sensible defaults."""
    job = {
        "title": title,
        "company": company,
        "location": location,
        "type": "full-time",
        "experience_level": "mid",
        "salary_min": None,
        "salary_max": None,
        "salary_currency": "USD",
        "description": "Build things.",
        "requirements": [],
        "tags": ["Python"],
        "posted_at": iso_ago(1),
        "source": "test",
        "source_url": "https://example.com/job",
        "url": "https://example.com/apply",
        "logo": None,
        "external_id": "t-1",
    }
    job.update(overrides)
    return job
