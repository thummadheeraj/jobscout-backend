"""Shared scraper types. Port of types.ts."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypedDict

JobType = Literal["full-time", "part-time", "contract", "internship", "remote"]
ExperienceLevel = Literal["entry", "mid", "senior", "lead", "executive"]


class NormalizedJob(TypedDict):
    title: str
    company: str
    location: str
    type: JobType
    experience_level: ExperienceLevel
    salary_min: int | None
    salary_max: int | None
    salary_currency: str
    description: str
    requirements: list[str]
    tags: list[str]
    posted_at: str
    source: str
    source_url: str
    url: str
    logo: str | None
    external_id: str | None


@dataclass
class ScraperResult:
    source: str
    jobs: list[NormalizedJob]
    duration_ms: int
    error: str | None = None
