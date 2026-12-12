"""Request and response shapes shared by the routes. Field names match what the frontend sends and reads."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

MAX_TEXT = 30_000


class ExperienceItem(BaseModel):
    role: str = ""
    company: str = ""
    period: str = ""
    bullets: list[str] = Field(default_factory=list)


class ExtraSection(BaseModel):
    """A section we keep as-is, such as Projects or Certifications."""

    title: str = ""
    lines: list[str] = Field(default_factory=list)


class Resume(BaseModel):
    """The structured resume the Tailor page shows, copies and exports."""

    name: str = ""
    contact: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[ExperienceItem] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list)
    sections: list[ExtraSection] = Field(default_factory=list)


TemplateName = Literal["classic", "modern", "compact"]
ExperienceLevel = Literal["entry", "mid", "senior"]


class TailorRequest(BaseModel):
    job_description: str = Field(min_length=40, max_length=MAX_TEXT)
    resume_text: str = Field(min_length=40, max_length=MAX_TEXT)
    template: TemplateName = "classic"
    experience_level: ExperienceLevel | None = None

    @field_validator("job_description", "resume_text")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class TailorResponse(BaseModel):
    resume: Resume
    match_score: int
    matched_keywords: list[str]
    missing_keywords: list[str]
    template: TemplateName
    engine: Literal["ai", "rules"]  # which path produced the resume
    warnings: list[str] = Field(default_factory=list)


class AtsRequest(BaseModel):
    job_description: str = Field(min_length=40, max_length=MAX_TEXT)
    resume_text: str = Field(min_length=40, max_length=MAX_TEXT)


class CategoryScore(BaseModel):
    name: str
    matched: int
    total: int
    pct: int


class ExperienceCheck(BaseModel):
    required: int
    found: float | None = None
    meets: bool | None = None


class AtsResponse(BaseModel):
    score: int
    categories: list[CategoryScore]
    matched: list[str]
    missing: list[str]
    total: int
    experience: ExperienceCheck | None = None


class ExtractResponse(BaseModel):
    text: str
    chars: int
