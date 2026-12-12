from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "jobs": await request.app.state.jobs.count_jobs(),
        "store": type(request.app.state.jobs).__name__,
        "ai": "configured" if settings.llm_configured else "rules-only",
        "auth": settings.auth_mode,
    }
