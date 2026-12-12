"""Operator endpoints, protected by the shared SERVICE_API_KEY (not by a user session)."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Header, HTTPException, Query, Request

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _check_key(request: Request, authorization: str | None) -> None:
    key = request.app.state.settings.service_api_key
    if len(key) < 16:
        raise HTTPException(status_code=503, detail="Admin endpoints are disabled: set SERVICE_API_KEY (16+ characters).")
    given = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    # Constant-time comparison, so response timing does not leak the key.
    if not hmac.compare_digest(given.encode(), key.encode()):
        raise HTTPException(status_code=401, detail="Invalid admin key.")


@router.post("/scrape")
async def scrape(request: Request, sources: str = Query("", max_length=200), authorization: str | None = Header(default=None)) -> dict:
    """Run the job scraper once, for the given sources (comma separated) or all of them."""
    _check_key(request, authorization)
    from app.scraper.runner import run_scrape  # imported here so the API starts even if the scraper is unused

    chosen = [s.strip() for s in sources.split(",") if s.strip()] or None
    results = await run_scrape(request.app.state.jobs, chosen)
    return {"results": results, "total_jobs": await request.app.state.jobs.count_jobs()}
