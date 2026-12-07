"""Authentication of the ``/profiler`` endpoints (issue #47).

With ``ENABLE_AUTH`` on (the default), every request needs a Keycloak access
token that is verified like the document endpoints' tokens (RS256 signature
against the realm's keys, issuer ``OIDC_ISSUER_URL``, audience ``OIDC_AUDIENCE``,
expiry) and that carries a privileged realm role: ``dg_admin``, ``dg_system`` or
``dg_dataset-curator`` (``PROFILER_ALLOWED_ROLES``). The caller is the
dg-data-workflow's Airflow client, which holds ``dg_system``.

Until v1.0.4 the token was decoded without checking its signature and only had
to carry ``client_id == "airflow"``, so anyone could forge one.
"""

import os
from typing import Optional

from fastapi import Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.errors import ServiceError
from dataset_profiler.routes.document_auth import verified_claims

# auto_error=False: a missing token is answered here, as a 401 in the common
# error format, instead of FastAPI's 403 "Not authenticated".
security = HTTPBearer(auto_error=False)

DEFAULT_PROFILER_ROLES = "dg_admin,dg_system,dg_dataset-curator"


def is_auth_enabled() -> bool:
    return os.environ.get("ENABLE_AUTH", "true").lower() in ["1", "true", "yes", "on"]


def profiler_roles() -> set[str]:
    raw = os.environ.get("PROFILER_ALLOWED_ROLES") or DEFAULT_PROFILER_ROLES
    return {role.strip() for role in raw.split(",") if role.strip()}


def _realm_roles(claims: dict) -> set[str]:
    return set((claims.get("realm_access") or {}).get("roles") or [])


def validate_token(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(security),
) -> Optional[dict]:
    """FastAPI dependency: the caller's verified claims, or None when ENABLE_AUTH is off.

    Raises ServiceError: ``AUTH_TOKEN_MISSING`` or ``AUTH_TOKEN_INVALID`` (401),
    ``AUTH_ROLE_REQUIRED`` (403), ``AUTH_UNAVAILABLE`` or ``SERVICE_NOT_CONFIGURED`` (503).
    """
    if not is_auth_enabled():
        return None
    if credentials is None or not credentials.credentials:
        raise ServiceError("AUTH_TOKEN_MISSING", "Missing bearer token",
                           headers={"WWW-Authenticate": "Bearer"})

    claims = verified_claims(credentials.credentials)
    accepted = profiler_roles()
    if not _realm_roles(claims) & accepted:
        logger.warning("Profiler caller lacks the required role", user_id=claims.get("sub"),
                       client_id=claims.get("azp"), roles=sorted(_realm_roles(claims)))
        raise ServiceError("AUTH_ROLE_REQUIRED",
                           f"One of these roles is required: {', '.join(sorted(accepted))}",
                           context={"roles": sorted(accepted)})
    return claims
