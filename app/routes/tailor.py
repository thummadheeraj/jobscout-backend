"""Resume tailoring and file export. Pro only."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from app.auth import User, require_pro
from app.models import Resume, TailorRequest, TailorResponse, TemplateName
from app.services import export
from app.services.tailor import tailor

router = APIRouter(prefix="/api/tailor", tags=["tailor"])


@router.post("", response_model=TailorResponse)
async def tailor_resume(body: TailorRequest, request: Request, user: User = Depends(require_pro)) -> TailorResponse:
    settings, usage = request.app.state.settings, request.app.state.usage
    if usage.remaining(user.id, "tailor", "month", settings.tailor_monthly_limit) <= 0:
        raise HTTPException(status_code=429, detail=f"You have used all {settings.tailor_monthly_limit} tailored resumes for this month.")
    if not usage.allow_burst(user.id, "tailor", settings.tailor_per_minute):
        raise HTTPException(status_code=429, detail="You are going a little fast. Wait a minute and try again.")

    result = await tailor(settings, body.resume_text, body.job_description, body.experience_level)
    # Only AI rewrites cost anything, so only they count against the monthly allowance.
    if result["engine"] == "ai":
        usage.record(user.id, "tailor", "month")
    return TailorResponse(template=body.template, **result)


@router.post("/export")
async def export_resume(
    resume: Resume,
    format: str = Query("docx", pattern="^(docx|pdf)$"),
    template: TemplateName = Query("classic"),
    _: User = Depends(require_pro),
) -> Response:
    if not (resume.name or resume.summary or resume.experience or resume.skills or resume.sections):
        raise HTTPException(status_code=400, detail="There is nothing to export yet. Tailor a resume first.")
    data = export.render(resume, format, template)
    slug = re.sub(r"[^a-z0-9]+", "_", resume.name.lower()).strip("_") or "tailored"
    return Response(
        content=data,
        media_type=export.MEDIA_TYPES[format],
        headers={"Content-Disposition": f'attachment; filename="{slug}_resume.{format}"', "Cache-Control": "no-store"},
    )
