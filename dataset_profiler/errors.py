"""DataGEMS common error format (datagems-eosc/dg-feature-tracking#9).

Every 4XX and 5XX response of the API carries one JSON error object::

    {"source": "dg-dataset-profiler", "code": "RAY_UNAVAILABLE", "visibility": "system",
     "message": "...", "context": {...}, "correlationId": "...", "causes": [...],
     "detail": "..."}

``detail`` is FastAPI's field from before the format, kept so that existing
callers do not break. ``code`` is stable: callers may build logic on it, so
codes are never renamed or reused. Every code is declared in ``CODES`` and
listed in docs/docs/error-codes.md (a test keeps the two in step).

No error body may carry internal details (raw exception text, hosts, paths,
tokens, SQL): those are logged under the request's ``correlationId`` instead.
"""

import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

import structlog
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from dataset_profiler.configs.config_logging import logger

SOURCE = "dg-dataset-profiler"
# Header DataGEMS services use to log a request under one id across services.
CORRELATION_HEADER = "x-tracking-correlation"
_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ERROR_OBJECT_KEYS = ("source", "code", "visibility", "message")


@dataclass(frozen=True)
class ErrorSpec:
    """One error code: its HTTP status, who the message is for, and what it means."""
    code: str
    status: int
    visibility: str  # "user": the UI may show the message as is; "system": it shows a generic one
    meaning: str
    action: str


def _spec(code: str, status: int, visibility: str, meaning: str, action: str) -> ErrorSpec:
    return ErrorSpec(code, status, visibility, meaning, action)


CODES: Dict[str, ErrorSpec] = {s.code: s for s in [
    # Any endpoint
    _spec("VALIDATION_ERROR", 422, "user",
          "The request body, path or query is not valid. `context.errors` lists the fields.",
          "Fix the listed fields and send the request again."),
    _spec("ROUTE_NOT_FOUND", 404, "system", "No endpoint has this path.",
          "Check the path and the service's base URL."),
    _spec("METHOD_NOT_ALLOWED", 405, "system", "The endpoint exists but not for this HTTP method.",
          "Use the method the API reference gives."),
    _spec("UNAUTHENTICATED", 401, "system",
          "The `/profiler` endpoints: the token is missing or invalid.",
          "Send a valid access token in the `Authorization: Bearer` header."),
    _spec("FORBIDDEN", 403, "system",
          "The `/profiler` endpoints: the token is not allowed to call them, or none was sent.",
          "Call with a token of an allowed client."),
    _spec("SERVICE_NOT_CONFIGURED", 503, "system",
          "A setting this request needs is missing on the deployment (MoMa or Gateway URL, "
          "identity provider or dataset storage).",
          "Report it with the correlationId: the deployment must be fixed."),
    _spec("INTERNAL_ERROR", 500, "system", "An unexpected error. Its details are in the logs.",
          "Retry; if it persists, report it with the correlationId."),
    _spec("HTTP_ERROR", 400, "system",
          "Any other error status not covered by a code above (the response's own status applies).",
          "Read the message."),
    # Authentication of the document endpoints
    _spec("AUTH_TOKEN_MISSING", 401, "system", "No bearer token was sent.",
          "Send an access token in the `Authorization: Bearer` header."),
    _spec("AUTH_TOKEN_INVALID", 401, "system",
          "The token's signature, issuer, audience or expiry is not valid.",
          "Get a new token for this environment's realm and audience."),
    _spec("AUTH_ROLE_REQUIRED", 403, "user",
          "The caller has none of the roles allowed to convert documents. `context.roles` lists them.",
          "Ask an administrator for one of the roles."),
    _spec("AUTH_UNAVAILABLE", 503, "system", "The identity provider's signing keys cannot be fetched.",
          "Retry shortly."),
    # Profiling
    _spec("RAY_UNAVAILABLE", 503, "system", "The Ray cluster that runs profiling and conversion is unavailable.",
          "Retry shortly."),
    _spec("PROFILE_NOT_FOUND", 404, "system",
          "No profile for this job id: the job is unknown, still running or failed.",
          "Check `/profiler/job_status/{id}` and retry once it is ready."),
    _spec("CDD_PROFILE_NOT_FOUND", 404, "system",
          "The dataset has no CDD profile: it was never profiled, or its profile file is gone.",
          "Profile the dataset first; the CDD profile is written when the heavy profile completes."),
    _spec("CDD_PROFILE_UNREADABLE", 500, "system",
          "The dataset's CDD profile file is not a JSON object. The path is in the logs.",
          "Report it with the correlationId; re-profiling the dataset writes the file again."),
    # Document endpoints
    _spec("INVALID_AP", 422, "system",
          "The Analytical Pattern has no single `Document_Convert_Operator`, or its inputs and "
          "outputs do not match.", "Fix the AP; the message names the problem."),
    _spec("TOO_MANY_FILES", 422, "user",
          "More files than `DOCUMENT_MAX_FILES` in one request. `context` has `requested` and `max`.",
          "Split the files over several requests."),
    _spec("INVALID_DATASET_ID", 422, "user", "The dataset id is not a UUID.", "Send the dataset's UUID."),
    _spec("FILE_OBJECT_NOT_FOUND", 404, "user",
          "The FileObject does not exist, or the caller may not see it.",
          "Check the id and the caller's access to the dataset."),
    _spec("FILE_OBJECT_ACCESS_DENIED", 403, "user", "MoMa refused the caller access to the FileObject.",
          "Ask for access to the dataset."),
    _spec("DATASET_GRANT_REQUIRED", 403, "user",
          "The caller lacks the context grant this endpoint needs on the dataset of a requested "
          "file: `dg_ds-download` for `/documents/convert`, `dg_ds-search` for "
          "`/documents/convert4ap`. `context` has `grant` and the `datasetIds` without it.",
          "Ask the dataset's owner for the grant."),
    _spec("NOT_A_FILE_OBJECT", 400, "user", "The id names a node that is not a `cr:FileObject`.",
          "Send the id of a FileObject."),
    _spec("NOT_A_PDF", 400, "user", "The FileObject is not a PDF; only PDFs are converted. "
          "Reported on that file only: the request still succeeds.",
          "Nothing, or send PDF FileObjects only."),
    _spec("FILE_NOT_ON_STORAGE", 400, "user",
          "The FileObject's `contentUrl` is not a file on the dataset storage, or lies outside it.",
          "Only files uploaded to a DataGEMS dataset can be converted."),
    _spec("FILE_NOT_IN_DATASET", 400, "user", "The FileObject is not a file of the named dataset.",
          "Name the dataset that holds the file, or leave the dataset out."),
    _spec("FILE_MISSING_ON_STORAGE", 404, "user", "The FileObject's file is missing on the dataset storage.",
          "Report it: the dataset's files are incomplete."),
    _spec("PDF_UNREADABLE", 400, "user", "The PDF cannot be opened. Reported on that file only: "
          "the request still succeeds.", "Check the file; it may be damaged or encrypted."),
    _spec("PDF_TOO_MANY_PAGES", 400, "user",
          "The PDF has more pages than `DOCUMENT_MAX_PAGES`. Reported on that file only: the "
          "request still succeeds.", "Split the document."),
    _spec("CONVERSION_TIMEOUT", 504, "user",
          "The conversion takes longer than the request timeout. It goes on and fills the cache.",
          "Retry later: finished files are then served from the cache."),
    _spec("MOMA_UNREACHABLE", 424, "system", "MoMa could not be reached to look the FileObjects up.",
          "Retry shortly."),
    _spec("MOMA_ERROR", 424, "system",
          "MoMa answered with an error or an unreadable answer. `causes` holds MoMa's error.",
          "See `causes`; retry if MoMa was unavailable."),
    _spec("GATEWAY_UNREACHABLE", 424, "system",
          "The Gateway could not be reached to check the caller's dataset grants.", "Retry shortly."),
    _spec("GATEWAY_ERROR", 424, "system",
          "The Gateway answered the grant check with an error or an unreadable answer. `causes` "
          "holds the Gateway's error.", "See `causes`; retry if the Gateway was unavailable."),
]}

# Codes for errors raised as plain HTTPException (FastAPI, Starlette, /profiler auth).
_STATUS_CODES = {401: "UNAUTHENTICATED", 403: "FORBIDDEN", 405: "METHOD_NOT_ALLOWED",
                 422: "VALIDATION_ERROR", 500: "INTERNAL_ERROR"}


class ServiceError(StarletteHTTPException):
    """An error of this service, answered in the common format.

    It is an HTTPException, so an app without the handlers of this module still
    answers with its status and ``detail``.
    """

    def __init__(self, code: str, message: str, *, context: Optional[Dict[str, Any]] = None,
                 causes: Optional[List[Dict[str, Any]]] = None,
                 headers: Optional[Mapping[str, str]] = None):
        spec = CODES[code]
        super().__init__(status_code=spec.status, detail=message, headers=dict(headers or {}) or None)
        self.code = code
        self.visibility = spec.visibility
        self.message = message
        self.context = context
        self.causes = causes or []


class ErrorResponse(BaseModel):
    """The common DataGEMS error object, on every 4XX and 5XX response."""
    source: str = Field(examples=[SOURCE])
    code: str = Field(examples=["FILE_OBJECT_NOT_FOUND"])
    visibility: str = Field(examples=["user"], description="`user` or `system`")
    message: str
    context: Optional[Dict[str, Any]] = None
    correlationId: Optional[str] = None
    causes: List[Dict[str, Any]] = Field(default_factory=list)
    detail: Optional[Any] = Field(default=None, description="Kept from before the common format")


ERROR_RESPONSES: Dict[int | str, Dict[str, Any]] = {
    "4XX": {"model": ErrorResponse, "description": "Client error, in the common error format"},
    "5XX": {"model": ErrorResponse, "description": "Server error, in the common error format"},
}


# -- Errors of the services this one calls -----------------------------------------------


def is_error_object(body: Any) -> bool:
    return isinstance(body, dict) and all(isinstance(body.get(k), (str, int)) and body.get(k) != ""
                                          for k in _ERROR_OBJECT_KEYS)


def upstream_causes(status_code: int, body: Any, source: str) -> List[Dict[str, Any]]:
    """The ``causes`` for a failed call: the called service's error, then its own causes.

    A body that is not a valid error object is never copied (it may hold internal
    details): an entry is made of what is known instead.
    """
    if not is_error_object(body):
        return [{"statusCode": status_code, "source": source, "code": "UPSTREAM_ERROR",
                 "visibility": "system",
                 "message": f"{source} answered {status_code} without an error object"}]
    head = {k: v for k, v in body.items() if k != "causes"}
    head = {"statusCode": status_code, **head}
    rest = [c for c in (body.get("causes") or []) if isinstance(c, dict)]
    return [head, *rest]


# -- Correlation id ------------------------------------------------------------------------


def correlation_id(request: Request) -> str:
    """The request's correlation id, as the middleware set it."""
    value = getattr(request.state, "correlation_id", None)
    return value or _incoming_or_new(request.headers.get(CORRELATION_HEADER))


def _incoming_or_new(value: Optional[str]) -> str:
    value = (value or "").strip()
    return value if _CORRELATION_ID.match(value) else uuid.uuid4().hex


class CorrelationIdMiddleware:
    """Takes the caller's correlation id (or makes one), logs under it, and returns it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = next((v.decode("latin-1") for k, v in scope["headers"]
                         if k.decode("latin-1").lower() == CORRELATION_HEADER), None)
        cid = _incoming_or_new(incoming)
        scope.setdefault("state", {})["correlation_id"] = cid

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if CORRELATION_HEADER not in headers:
                    headers[CORRELATION_HEADER] = cid
            await send(message)

        tokens = structlog.contextvars.bind_contextvars(correlation_id=cid)
        try:
            await self.app(scope, receive, send_with_header)
        finally:
            structlog.contextvars.reset_contextvars(**tokens)


# -- Handlers ------------------------------------------------------------------------------


def error_response(request: Request, status_code: int, code: str, visibility: str, message: str,
                   *, context: Optional[Dict[str, Any]] = None,
                   causes: Optional[List[Dict[str, Any]]] = None, detail: Any = None,
                   headers: Optional[Mapping[str, str]] = None) -> JSONResponse:
    cid = correlation_id(request)
    body: Dict[str, Any] = {"source": SOURCE, "code": code, "visibility": visibility,
                            "message": message}
    if context:
        body["context"] = context
    body["correlationId"] = cid
    body["causes"] = causes or []
    body["detail"] = message if detail is None else detail
    response_headers = {**(headers or {}), CORRELATION_HEADER: cid}
    return JSONResponse(jsonable_encoder(body), status_code=status_code, headers=response_headers)


async def _service_error(request: Request, exc: ServiceError) -> JSONResponse:
    return error_response(request, exc.status_code, exc.code, exc.visibility, exc.message,
                          context=exc.context, causes=exc.causes, headers=exc.headers)


async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if isinstance(exc, ServiceError):
        return await _service_error(request, exc)
    status_code = exc.status_code
    if status_code == 404 and exc.detail == "Not Found":
        code = "ROUTE_NOT_FOUND"
    else:
        code = _STATUS_CODES.get(status_code, "HTTP_ERROR")
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else "The request failed."
    return error_response(request, status_code, code, "system", message,
                          detail=exc.detail, headers=exc.headers)


def _field(loc) -> str:
    parts = list(loc)
    if parts and parts[0] in ("body", "query", "path", "header", "cookie"):
        parts = parts[1:]
    out = ""
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "body"


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    return error_response(
        request, 422, "VALIDATION_ERROR", "user", "The request is not valid.",
        context={"errors": [{"field": _field(e.get("loc", ())), "message": e.get("msg", "")}
                            for e in errors]},
        detail=jsonable_encoder(errors))


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error", path=request.url.path, correlation_id=correlation_id(request))
    return error_response(request, 500, "INTERNAL_ERROR", "system",
                          "An unexpected error occurred. Report the correlationId to the operators.")


def install_error_handling(app: FastAPI) -> None:
    """Answer every error of ``app`` in the common format, with a correlation id."""
    app.add_middleware(CorrelationIdMiddleware)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled)
