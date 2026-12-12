"""Job storage. `build_job_store` picks the implementation from settings, for the API and the scraper CLI alike."""
from __future__ import annotations

from app.config import Settings

from .memory import MemoryJobStore
from .supabase import SupabaseJobStore


def build_job_store(settings: Settings):
    """Supabase when its URL and key are configured, otherwise the in-memory store saved to a JSON file."""
    if settings.supabase_configured:
        return SupabaseJobStore(settings.supabase_url, settings.supabase_service_role_key)
    return MemoryJobStore(settings.jobs_file)
