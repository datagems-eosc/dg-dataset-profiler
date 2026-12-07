"""Dataset context grants of the caller, for the document endpoints (issue #47, A4).

MoMa only checks ``dg_ds-browse`` when it returns a FileObject's node, but the
document endpoints read the file's content. As agreed with dg-aai:

* ``/documents/convert`` returns the content to the caller, so it needs
  ``dg_ds-download`` on the file's dataset;
* ``/documents/convert4ap`` feeds the content to keyword matching, a
  content-based search whose result is not the document, so it needs
  ``dg_ds-search``.

Callers with a privileged realm role (``dg_admin``, ``dg_system``,
``dg_dataset-curator``) hold no context grants and are not checked, as in the
other DataGEMS services. The grants are read from the Gateway with the
caller's own token: ``GET {GATEWAY_API_URL}/api/principal/me/context-grants/dataset``
answers the caller's effective roles per dataset, those given to the user and
those given to a user group the user belongs to.
"""

import os
import uuid
from typing import Dict, Iterable, Optional, Set

import requests

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.errors import CORRELATION_HEADER, ServiceError, upstream_causes
from dataset_profiler.routes.document_auth import PRIVILEGED_ROLES

GATEWAY_TIMEOUT_SECONDS = 15
GATEWAY_SOURCE = "dg-app-api"

SEARCH_GRANT = "dg_ds-search"
DOWNLOAD_GRANT = "dg_ds-download"


def convert4ap_grant() -> str:
    return os.environ.get("DOCUMENTS_CONVERT4AP_GRANT") or SEARCH_GRANT


def convert_grant() -> str:
    return os.environ.get("DOCUMENTS_CONVERT_GRANT") or DOWNLOAD_GRANT


def gateway_api_url() -> str:
    """The Gateway's base URL, e.g. ``https://datagems-dev.scayle.es/gw`` (no default)."""
    url = os.environ.get("GATEWAY_API_URL")
    if not url:
        logger.error("GATEWAY_API_URL is not set, dataset grants cannot be checked")
        raise ServiceError("SERVICE_NOT_CONFIGURED",
                           "The service is not configured to check dataset grants")
    return url.rstrip("/")


def is_privileged(claims: dict) -> bool:
    return bool(set((claims.get("realm_access") or {}).get("roles") or []) & PRIVILEGED_ROLES)


def fetch_dataset_grants(dataset_ids: Iterable[str], token: str,
                         correlation_id: Optional[str] = None) -> Dict[str, Set[str]]:
    """The caller's context roles per dataset, as the Gateway answers them."""
    ids = sorted(set(dataset_ids))
    headers = {"accept": "application/json", "Authorization": f"Bearer {token}"}
    if correlation_id:
        headers[CORRELATION_HEADER] = correlation_id
    url = f"{gateway_api_url()}/api/principal/me/context-grants/dataset"
    try:
        response = requests.get(url, params=[("id", i) for i in ids], headers=headers,
                                timeout=GATEWAY_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        logger.error("Gateway unreachable for the grant check", error=str(e))
        raise ServiceError("GATEWAY_UNREACHABLE",
                           "The Gateway could not be reached to check dataset grants")
    body = _json_or_none(response)
    if not response.ok or not isinstance(body, dict):
        logger.error("Gateway error during the grant check", status_code=response.status_code,
                     response_text=response.text[:500])
        raise ServiceError("GATEWAY_ERROR",
                           f"The Gateway answered {response.status_code} to the grant check",
                           causes=upstream_causes(response.status_code, body, GATEWAY_SOURCE))
    grants: Dict[str, Set[str]] = {}
    for key, roles in body.items():
        try:
            dataset_id = str(uuid.UUID(str(key)))
        except ValueError:
            continue
        grants[dataset_id] = {r for r in (roles or []) if isinstance(r, str)}
    return grants


def _json_or_none(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return None


def require_dataset_grant(claims: Optional[dict], token: Optional[str],
                          dataset_ids: Iterable[Optional[str]], grant: str,
                          correlation_id: Optional[str] = None) -> None:
    """Raise 403 DATASET_GRANT_REQUIRED unless the caller holds ``grant`` on every dataset.

    No check when authentication is off (``claims`` is None) or the caller is
    privileged. A file whose dataset is unknown (``None``) is refused.
    """
    if claims is None or is_privileged(claims):
        return
    wanted = list(dataset_ids)
    known = {d for d in wanted if d is not None}
    grants = fetch_dataset_grants(known, token or "", correlation_id) if known else {}
    missing = sorted(d for d in known if grant not in grants.get(d, set()))
    if missing or None in wanted:
        logger.warning("Caller lacks the dataset grant", grant=grant, datasets=missing,
                       unknown_dataset=None in wanted, user_id=claims.get("sub"),
                       client_id=claims.get("azp"))
        raise ServiceError(
            "DATASET_GRANT_REQUIRED",
            f"The {grant} grant is required on the dataset of every requested file",
            context={"grant": grant, "datasetIds": missing})
