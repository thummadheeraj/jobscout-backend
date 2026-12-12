"""Resume upload (text extraction) and the keyword check. Both are open to every signed-in user."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile

from app.auth import User, current_plan, current_user
from app.models import AtsRequest, AtsResponse, ExtractResponse
from app.services.extract import ExtractError, extract_text
from app.services.keywords import check_resume

router = APIRouter(prefix="/api", tags=["resume"])


@router.post("/resume/extract", response_model=ExtractResponse)
async def extract(request: Request, file: UploadFile = File(...), user: User = Depends(current_user), plan: str = Depends(current_plan)) -> ExtractResponse:
    settings, usage = request.app.state.settings, request.app.state.usage
    limit = settings.extract_daily_limit_pro if plan == "pro" else settings.extract_daily_limit_free
    if usage.remaining(user.id, "extract", "day", limit) <= 0:
        raise HTTPException(status_code=429, detail=f"You have reached today's limit of {limit} uploads. You can still paste your resume text.")

    # Read one byte past the limit so an oversized file is rejected without loading all of it.
    data = await file.read(settings.max_upload_bytes + 1)
    try:
        text = extract_text(data, settings.max_upload_bytes)
    except ExtractError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        await file.close()

    usage.record(user.id, "extract", "day")
    text = text[: settings.max_text_chars]
    return ExtractResponse(text=text, chars=len(text))


@router.post("/ats/check", response_model=AtsResponse)
async def ats_check(body: AtsRequest, _: User = Depends(current_user)) -> AtsResponse:
    """The same keyword check the browser runs, for clients that would rather call the API."""
    return AtsResponse(**check_resume(body.resume_text, body.job_description))
