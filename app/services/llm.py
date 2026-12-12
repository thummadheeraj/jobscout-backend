"""Minimal client for any OpenAI-compatible chat completions API (the free providers all speak this format).

Configured by LLM_BASE_URL, LLM_API_KEY and LLM_MODEL. When they are unset, tailoring uses rules only.
"""
from __future__ import annotations

import json
import re

import httpx

from app.config import Settings


class LLMError(Exception):
    """The provider failed, timed out, or returned something we could not use."""


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def parse_json_object(content: str) -> dict:
    """Parse a JSON object from model output, tolerating code fences and stray text around it."""
    text = _FENCE.sub("", content.strip())
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("The AI response was not valid JSON.") from None
        try:
            data = json.loads(text[start : end + 1])
        except ValueError:
            raise LLMError("The AI response was not valid JSON.") from None
    if not isinstance(data, dict):
        raise LLMError("The AI response was not a JSON object.")
    return data


async def complete_json(settings: Settings, system: str, user: str, client: httpx.AsyncClient | None = None) -> dict:
    """One chat completion that must return a JSON object."""
    payload = {
        "model": settings.llm_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.3,
        "max_tokens": 4096,
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}
    owns = client is None
    client = client or httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
    try:
        res = await client.post(f"{settings.llm_base_url}/chat/completions", json=payload, headers=headers)
    except httpx.HTTPError as e:
        raise LLMError(f"Could not reach the AI provider ({type(e).__name__}).") from e
    finally:
        if owns:
            await client.aclose()

    if res.status_code == 429:
        raise LLMError("The AI provider's rate limit was reached.")
    if res.status_code >= 400:
        raise LLMError(f"The AI provider returned an error ({res.status_code}).")
    try:
        content = res.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise LLMError("The AI provider returned an unexpected response.") from None
    if not isinstance(content, str) or not content.strip():
        raise LLMError("The AI provider returned an empty response.")
    return parse_json_object(content)
