"""JobScout API. Run with: uvicorn app.main:app --reload --port 8000"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.plans import StaticPlans, SupabasePlans
from app.routes import admin, health, jobs, me, resume, tailor
from app.store import build_job_store
from app.store.supabase import SupabaseError
from app.usage import UsageLimits

log = logging.getLogger("jobscout")


def create_app(settings: Settings | None = None, *, jobs_store=None, plans=None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = None
        if settings.scraper_enabled:
            from app.scraper.runner import run_forever

            task = asyncio.create_task(run_forever(app.state.jobs))
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for resource in (app.state.jobs, app.state.plans):
            close = getattr(resource, "aclose", None)
            if close:
                await close()

    app = FastAPI(title="JobScout API", version="1.0.0", lifespan=lifespan, docs_url=None if settings.is_production else "/docs", redoc_url=None)
    app.state.settings = settings
    app.state.usage = UsageLimits()

    app.state.jobs = jobs_store if jobs_store is not None else build_job_store(settings)

    if plans is not None:
        app.state.plans = plans
    elif settings.auth_mode == "dev":
        app.state.plans = StaticPlans(settings.dev_plan)
    elif settings.supabase_configured:
        app.state.plans = SupabasePlans(settings)
    else:
        app.state.plans = StaticPlans("free")  # nothing to read plans from: nobody gets Pro

    # A page of jobs is mostly description text, which compresses to a fraction of its size.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Dev-User"],
        expose_headers=["Content-Disposition"],
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        """The frontend shows `detail` as a sentence, so turn the first validation error into one."""
        first = exc.errors()[0] if exc.errors() else {}
        field = str((first.get("loc") or ["request"])[-1]).replace("_", " ")
        kind = first.get("type", "")
        if kind == "string_too_short":
            message = f"The {field} is too short. Add a little more."
        elif kind == "string_too_long":
            message = f"The {field} is too long. Shorten it and try again."
        elif kind == "missing":
            message = f"The {field} is missing."
        else:
            message = f"The {field} is not valid."
        return JSONResponse(status_code=422, content={"detail": message})

    @app.exception_handler(SupabaseError)
    async def database_error(_: Request, exc: SupabaseError) -> JSONResponse:
        log.error("database error: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "The job database is not available right now. Please try again."})

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Something went wrong on our side. Please try again."})

    for module in (health, jobs, resume, tailor, me, admin):
        app.include_router(module.router)
    return app


app = create_app()
