"""Job search. A port of JobNudge's /api/jobs route: same filters, sorting, paging and response shape."""
from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.auth import User, require_pro
from app.store.base import DATE_WINDOWS_HOURS, JobQuery

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

SORTS = {"relevance", "date", "salary-high", "salary-low"}


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def to_api(row: dict) -> dict:
    """Database row -> the camelCase job the frontend renders."""
    return {
        "id": row["id"],
        "title": row.get("title", ""),
        "company": row.get("company", ""),
        "location": row.get("location", ""),
        "type": row.get("type", ""),
        "experienceLevel": row.get("experience_level", ""),
        "salary": {"min": row.get("salary_min") or 0, "max": row.get("salary_max") or 0, "currency": row.get("salary_currency") or "USD"},
        "description": row.get("description", ""),
        "requirements": row.get("requirements") or [],
        "tags": row.get("tags") or [],
        "postedAt": row.get("posted_at"),
        "source": row.get("source", ""),
        "url": row.get("url", ""),
        "logo": row.get("logo"),
    }


@router.get("")
async def list_jobs(
    request: Request,
    keyword: str = Query("", max_length=200),
    location: str = Query("", max_length=100),
    type: str = Query("", max_length=100),
    experienceLevel: str = Query("", max_length=100),
    salaryMin: int = Query(0, ge=0),
    salaryMax: int = Query(0, ge=0),
    sources: str = Query("", max_length=200),
    role: str = Query("", max_length=200),
    ids: str = Query("", max_length=4000),
    datePosted: str = Query("any"),
    sort: str = Query("date"),
    page: int = Query(1, ge=1, le=10_000),
    pageSize: int = Query(24, ge=1, le=50),
    _: User = Depends(require_pro),
) -> dict:
    query = JobQuery(
        keyword=keyword.strip(),
        location=location.strip(),
        types=_csv(type),
        experience_levels=_csv(experienceLevel),
        sources=_csv(sources),
        role=role.strip(),
        ids=_csv(ids)[:100],
        salary_min=salaryMin,
        salary_max=salaryMax,
        date_posted=datePosted if datePosted in DATE_WINDOWS_HOURS else "any",
        sort=sort if sort in SORTS else "date",
        page=page,
        page_size=pageSize,
    )
    rows, total = await request.app.state.jobs.query_jobs(query)
    return {"jobs": [to_api(r) for r in rows], "total": total, "page": page, "pageSize": pageSize, "totalPages": math.ceil(total / pageSize)}


@router.get("/{job_id}")
async def get_job(job_id: str, request: Request, _: User = Depends(require_pro)) -> dict:
    row = await request.app.state.jobs.get_job(job_id)
    if not row or not row.get("is_active", True):
        raise HTTPException(status_code=404, detail="That job is no longer available.")
    return to_api(row)
