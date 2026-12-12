"""Settings, read once from environment variables. See .env.example for what each one does."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache


def _flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    env: str = "development"  # "production" turns off every development shortcut

    # Supabase. Empty until the project is connected; the API then runs on in-memory stores.
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    supabase_jwt_secret: str = ""  # legacy HS256 projects. Leave empty to verify with the project's JWKS.

    # "supabase" verifies real access tokens. "dev" trusts an X-Dev-User header and is refused in production.
    auth_mode: str = "supabase"
    dev_plan: str = "pro"  # plan given to every user in dev auth mode

    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:3000"])

    # AI provider: any OpenAI-compatible chat completions endpoint. Empty means rule-based tailoring only.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = 60

    # Limits
    tailor_monthly_limit: int = 100
    tailor_per_minute: int = 6
    extract_daily_limit_free: int = 5
    extract_daily_limit_pro: int = 20
    max_upload_bytes: int = 5 * 1024 * 1024
    max_text_chars: int = 30_000

    # Jobs
    jobs_file: str = "data/jobs.json"  # where the in-memory store persists between restarts
    scraper_enabled: bool = False  # run the scraper loop inside the API process
    service_api_key: str = ""  # shared secret for /api/admin/* (min 16 characters)

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)


@lru_cache
def get_settings() -> Settings:
    origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()]
    settings = Settings(
        env=os.getenv("ENV", "development").strip().lower(),
        supabase_url=os.getenv("SUPABASE_URL", "").rstrip("/"),
        supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        supabase_jwt_secret=os.getenv("SUPABASE_JWT_SECRET", ""),
        auth_mode=os.getenv("AUTH_MODE", "supabase").strip().lower(),
        dev_plan=os.getenv("DEV_PLAN", "pro").strip().lower(),
        cors_origins=origins,
        llm_base_url=os.getenv("LLM_BASE_URL", "").rstrip("/"),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", ""),
        llm_timeout_seconds=_int("LLM_TIMEOUT_SECONDS", 60),
        tailor_monthly_limit=_int("TAILOR_MONTHLY_LIMIT", 100),
        tailor_per_minute=_int("TAILOR_PER_MINUTE", 6),
        extract_daily_limit_free=_int("EXTRACT_DAILY_LIMIT_FREE", 5),
        extract_daily_limit_pro=_int("EXTRACT_DAILY_LIMIT_PRO", 20),
        jobs_file=os.getenv("JOBS_FILE", "data/jobs.json"),
        scraper_enabled=_flag("SCRAPER_ENABLED"),
        service_api_key=os.getenv("SERVICE_API_KEY", ""),
    )
    if settings.auth_mode == "dev" and settings.is_production:
        raise RuntimeError("AUTH_MODE=dev is not allowed when ENV=production")
    if settings.auth_mode not in {"supabase", "dev"}:
        raise RuntimeError("AUTH_MODE must be 'supabase' or 'dev'")
    return settings
