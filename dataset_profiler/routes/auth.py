"""Authentication of the ``/profiler`` endpoints.

What is enforced is unchanged: with ``ENABLE_AUTH=true`` the token is decoded
without checking its signature and must carry ``client_id == "airflow"``.

Issue #47 replaces this with a verified token (signature, issuer, audience,
expiry, as the document endpoints check it) and a privileged realm role
(``dg_admin``, ``dg_system`` or ``dg_dataset-curator``). Before enforcing that, a
**shadow check** evaluates the new rule on every request and only logs the
result ("Profiler auth shadow check"): the caller's ``azp``, audience and realm
roles, today's decision and the one the new rule would take. It never changes
the answer and never logs the token. ``PROFILER_AUTH_SHADOW=false`` turns it off;
it is skipped when ``OIDC_ISSUER_URL`` is not set, and pauses for 5 minutes after
the identity provider's keys could not be fetched.
"""

import os
import time
from typing import Any, Dict, Optional

import jwt
from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.errors import ServiceError
from dataset_profiler.routes.document_auth import verified_claims

security = HTTPBearer()
ENABLE_AUTH = os.environ.get("ENABLE_AUTH", "false").lower() == "true"

# The realm roles the enforced check of issue #47 will accept on /profiler.
PROFILER_ROLES = {"dg_admin", "dg_system", "dg_dataset-curator"}
# After the identity provider's keys could not be fetched, the shadow check pauses
# this long: a failed fetch is not cached, and each retry can take 10 s.
SHADOW_BACKOFF_SECONDS = 300
_shadow_paused_until = 0.0


def _shadow_enabled() -> bool:
    return os.environ.get("PROFILER_AUTH_SHADOW", "true").lower() in ["1", "true", "yes", "on"]


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _realm_roles(claims: dict) -> set:
    return set((claims.get("realm_access") or {}).get("roles") or [])


def current_decision(token: str) -> str:
    """What today's check does with the token (the rule validate_token enforces)."""
    if not ENABLE_AUTH:
        return "allow_auth_off"
    try:
        payload = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return "deny_token"
    return "allow" if payload.get("client_id") == "airflow" else "deny_client"


def shadow_decision(token: str) -> Dict[str, Any]:
    """The decision the enforced #47 rule would take, with what the caller's token holds.

    ``decision`` is ``allow``, ``deny_role`` (verified, but no privileged role),
    ``deny_token`` (signature, issuer, audience or expiry not valid) or
    ``unverifiable`` (keys or issuer unavailable: it would answer 503).
    """
    try:
        unverified = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        unverified = {}
    record: Dict[str, Any] = {
        "azp": unverified.get("azp"),
        "client_id": unverified.get("client_id"),
        "sub": unverified.get("sub"),
        "iss": unverified.get("iss"),
        "aud": _as_list(unverified.get("aud")),
        "roles": sorted(_realm_roles(unverified)),
    }
    try:
        claims = verified_claims(token, log_rejections=False)
    except ServiceError as e:
        cause = e.__cause__
        token_problem = e.code == "AUTH_TOKEN_INVALID"
        record.update(
            decision="deny_token" if token_problem else "unverifiable",
            would_allow=False,
            reason=type(cause).__name__ if cause is not None else e.code,
            # PyJWT's messages name the failed check ("Audience doesn't match"); a
            # network error's text is not logged here (it is logged where it happens).
            reason_detail=str(cause)[:200] if isinstance(cause, jwt.PyJWTError) else e.message,
        )
        return record
    matched = sorted(_realm_roles(claims) & PROFILER_ROLES)
    record.update(decision="allow" if matched else "deny_role", would_allow=bool(matched),
                  matched_roles=matched)
    return record


def _log_shadow(token: str, request: Optional[Request]) -> None:
    global _shadow_paused_until
    if not _shadow_enabled() or not os.environ.get("OIDC_ISSUER_URL"):
        return
    if time.monotonic() < _shadow_paused_until:
        return
    try:
        record = shadow_decision(token)
        if record["decision"] == "unverifiable":
            _shadow_paused_until = time.monotonic() + SHADOW_BACKOFF_SECONDS
        today = current_decision(token)
        logger.info("Profiler auth shadow check",
                    path=request.url.path if request is not None else None,
                    current_decision=today,
                    would_change=(today.startswith("allow")) != record["would_allow"],
                    **record)
    except Exception as e:  # noqa: BLE001 - the shadow check must never affect a request
        logger.warning("Profiler auth shadow check failed", error_type=type(e).__name__)


def validate_token(
    request: Request = None,
    credentials: HTTPAuthorizationCredentials = Security(security),
) -> Optional[dict]:
    """
    Validate the JWT token from the Authorization header.

    Args:
        request: The request, for the shadow check's log line
        credentials: The credentials extracted from the Authorization header

    Returns:
        The decoded token payload if valid

    Raises:
        HTTPException: If the token is invalid or missing when auth is enabled
    """
    _log_shadow(credentials.credentials, request)

    if not ENABLE_AUTH:
        return None

    try:
        token = credentials.credentials
        # We're not verifying the signature since we're only checking the client_id
        payload = jwt.decode(token, options={"verify_signature": False})

        # Check if client_id is 'airflow'
        if payload.get("client_id") != "airflow":
            logger.warning("Invalid client_id in token", client_id=payload.get("client_id"))
            raise HTTPException(
                status_code=403,
                detail="Invalid client credentials"
            )
        return payload
    except jwt.PyJWTError as e:
        logger.warning("JWT validation error", error=str(e))
        raise HTTPException(
            status_code=401,
            detail="Invalid authentication token"
        )


def get_token_if_enabled(
    credentials: HTTPAuthorizationCredentials = Security(security)
) -> Optional[dict]:
    """
    Get the token payload if auth is enabled, otherwise return None.
    This dependency can be used when auth is optional based on ENABLE_AUTH.

    Args:
        credentials: The credentials extracted from the Authorization header

    Returns:
        The decoded token payload if auth is enabled and token is valid, None otherwise
    """
    if not ENABLE_AUTH:
        return None

    return validate_token(credentials=credentials)
