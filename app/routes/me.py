"""The signed-in user's plan and remaining allowances, for the frontend to show."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.auth import User, current_plan, current_user

router = APIRouter(prefix="/api", tags=["account"])


@router.get("/me")
async def me(request: Request, user: User = Depends(current_user), plan: str = Depends(current_plan)) -> dict:
    settings, usage = request.app.state.settings, request.app.state.usage
    extract_limit = settings.extract_daily_limit_pro if plan == "pro" else settings.extract_daily_limit_free
    return {
        "id": user.id,
        "email": user.email,
        "plan": plan,
        "features": {"ats_check": True, "jobs": plan == "pro", "tailor": plan == "pro", "templates": plan == "pro", "export": plan == "pro"},
        "usage": {
            "tailor": {"used": usage.used(user.id, "tailor", "month"), "limit": settings.tailor_monthly_limit, "period": "month"},
            "extract": {"used": usage.used(user.id, "extract", "day"), "limit": extract_limit, "period": "day"},
        },
    }
