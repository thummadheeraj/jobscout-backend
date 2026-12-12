"""Who is calling, and what plan are they on.

The frontend sends the signed-in user's Supabase access token as `Authorization: Bearer <token>`. This module
verifies it and exposes two FastAPI dependencies: `current_user` (any signed-in user) and `require_pro`.
"""
from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from functools import lru_cache

import certifi
import jwt
from fastapi import Depends, Header, HTTPException, Request

from app.config import Settings


@dataclass(frozen=True)
class User:
    id: str
    email: str = ""


log = logging.getLogger("jobscout.auth")


class AuthError(Exception):
    pass


class AuthUnavailable(AuthError):
    """We could not check the token (for example the signing keys could not be fetched). Not the user's fault."""


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    # Use certifi's certificate bundle: some Python installs (python.org builds on macOS) ship without system
    # root certificates, and the key fetch would fail with CERTIFICATE_VERIFY_FAILED.
    context = ssl.create_default_context(cafile=certifi.where())
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=3600, ssl_context=context)


def verify_token(token: str, settings: Settings) -> User:
    """Verify a Supabase access token and return its user. Raises AuthError on anything suspicious."""
    options = {"require": ["exp", "sub"]}
    try:
        if settings.supabase_jwt_secret:
            # Legacy projects sign with a shared secret.
            claims = jwt.decode(token, settings.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated", options=options)
        elif settings.supabase_url:
            # Current projects sign with asymmetric keys published at the project's JWKS endpoint.
            key = _jwks_client(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json").get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["ES256", "RS256"], audience="authenticated", options=options)
        else:
            raise AuthError("Sign-in is not configured on the server yet.")
    except jwt.PyJWKClientConnectionError as e:
        # Our side could not reach the key server. Saying "log in again" would send the user in circles.
        log.error("could not fetch signing keys: %s", e)
        raise AuthUnavailable("We could not verify your session right now. Please try again in a moment.") from e
    except jwt.PyJWTError as e:
        log.info("token rejected: %s", type(e).__name__)
        raise AuthError("Your session is invalid or has expired. Please log in again.") from e
    if claims.get("role") not in (None, "authenticated"):
        raise AuthError("Your session is invalid or has expired. Please log in again.")
    return User(id=str(claims["sub"]), email=str(claims.get("email") or ""))


async def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    x_dev_user: str | None = Header(default=None),
) -> User:
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "dev":
        # Local development only (refused in production by config): no token needed.
        user = User(id=x_dev_user or "dev-user", email="dev@example.com")
    else:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Please log in first.")
        try:
            user = verify_token(authorization[7:].strip(), settings)
        except AuthError as e:
            status = 503 if isinstance(e, AuthUnavailable) or "not configured" in str(e) else 401
            raise HTTPException(status_code=status, detail=str(e)) from e
    request.state.user = user
    return user


async def current_plan(request: Request, user: User = Depends(current_user)) -> str:
    """"free" or "pro". Anything we cannot confirm counts as free."""
    plan = await request.app.state.plans.get_plan(user.id)
    request.state.plan = plan
    return plan


async def require_pro(plan: str = Depends(current_plan), user: User = Depends(current_user)) -> User:
    if plan != "pro":
        # 402 lets the frontend tell "needs an upgrade" apart from "not signed in".
        raise HTTPException(status_code=402, detail="This feature is part of Pro. Upgrade to use it.")
    return user
