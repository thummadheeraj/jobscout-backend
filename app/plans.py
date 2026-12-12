"""Where a user's plan comes from. The billing backend writes `entitlements`; this only reads it."""
from __future__ import annotations

import time

import httpx

from app.config import Settings


class StaticPlans:
    """Everyone gets the same plan. Used in dev auth mode and in tests."""

    def __init__(self, plan: str = "free", overrides: dict[str, str] | None = None) -> None:
        self.plan = plan
        self.overrides = overrides or {}

    async def get_plan(self, user_id: str) -> str:
        return self.overrides.get(user_id, self.plan)


class SupabasePlans:
    """Reads public.entitlements with the service role key. No row, or any error, means Free."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None, ttl_seconds: int = 60) -> None:
        self._url = f"{settings.supabase_url}/rest/v1/entitlements"
        self._headers = {"apikey": settings.supabase_service_role_key, "Authorization": f"Bearer {settings.supabase_service_role_key}"}
        self._client = client or httpx.AsyncClient(timeout=10)  # shared, so lookups reuse one connection
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[float, str]] = {}

    async def get_plan(self, user_id: str) -> str:
        hit = self._cache.get(user_id)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        plan = "free"
        try:
            res = await self._client.get(self._url, params={"user_id": f"eq.{user_id}", "select": "plan", "limit": "1"}, headers=self._headers)
            if res.status_code == 200:
                rows = res.json()
                if rows and rows[0].get("plan") == "pro":
                    plan = "pro"
        except (httpx.HTTPError, ValueError):
            plan = "free"  # fail closed: a lookup problem never grants Pro
        self._cache[user_id] = (time.monotonic() + self._ttl, plan)
        return plan

    async def aclose(self) -> None:
        await self._client.aclose()
