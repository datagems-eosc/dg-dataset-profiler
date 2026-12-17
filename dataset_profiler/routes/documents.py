"""MathE document endpoints: convert PDF FileObjects of a dataset to Markdown.

``POST /documents/convert4ap`` is the AP operator that DMM, the Task
Orchestrator, calls in the MathE keywords flow (Gateway, then DMM, then this
operator, then in-dataset-discovery's keyword matching). ``POST
/documents/convert`` does the same without an AP, for testing.

One request, one response: nothing to poll. Each FileObject is looked up in
MoMa with the caller's token (``file_objects``), the caller's grant on the
file's dataset is checked (``dataset_grants``: ``dg_ds-search`` for convert4ap,
``dg_ds-download`` for convert), and each file is converted in its own Ray
task and kept in a cache (``markdown_cache``). The handler never blocks its event
loop: MoMa, Redis and Ray calls run in threads.
"""

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import ray
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.document_processing.ap_payload import (
    APError,
    converted_entry,
    error_entry,
    parse_convert_ap,
    write_entries,
)
from dataset_profiler.document_processing.dataset_grants import (
    convert4ap_grant,
    convert_grant,
    require_dataset_grant,
)
from dataset_profiler.document_processing.file_objects import (
    ResolvedFile,
    check_dataset_id,
    locate_file_object,
    read_located,
)
from dataset_profiler.document_processing.markdown_cache import cache_key, get_cached
from dataset_profiler.document_processing.service import ConversionMode, ConvertResult
from dataset_profiler.errors import ServiceError, correlation_id
from dataset_profiler.job_manager import ray_client
from dataset_profiler.job_manager.document_job import CONVERSION_FAILED, convert_document_task
from dataset_profiler.routes.document_auth import bearer_token, require_document_access

# Below DMM's 300 s timeout for the services it calls.
DEFAULT_REQUEST_TIMEOUT_SECONDS = 240.0
DEFAULT_MAX_FILES = 20

router = APIRouter(prefix="/documents", tags=["MathE Documents"])


def request_timeout_seconds() -> float:
    value = os.environ.get("DOCUMENT_REQUEST_TIMEOUT_SECONDS")
    return float(value) if value else DEFAULT_REQUEST_TIMEOUT_SECONDS


def max_files() -> int:
    value = os.environ.get("DOCUMENT_MAX_FILES")
    return int(value) if value else DEFAULT_MAX_FILES


@dataclass
class FileOutcome:
    file_object_id: str
    # None when the file was not read (not a PDF).
    sha256: Optional[str]
    result: Optional[ConvertResult] = None
    error: Optional[str] = None


async def _all(calls) -> list:
    """Run blocking calls in threads, in parallel; the first failure, in call order, is raised."""
    found = await asyncio.gather(*(asyncio.to_thread(*call) for call in calls),
                                 return_exceptions=True)
    for item in found:
        if isinstance(item, BaseException):
            raise item
    return list(found)


async def _resolve(file_object_ids: List[str], token: Optional[str], dataset_id: Optional[str],
                   correlation_id: Optional[str], claims: Optional[Dict[str, Any]],
                   grant: str) -> List[ResolvedFile]:
    """Every FileObject's PDF: looked up in MoMa, the caller's grant checked, then opened."""
    located = await _all([(locate_file_object, i, token, dataset_id, correlation_id)
                          for i in file_object_ids])
    await asyncio.to_thread(require_dataset_grant, claims, token,
                            [f.dataset_id for f in located], grant, correlation_id)
    return await _all([(read_located, f) for f in located])


def _collect(refs: list) -> List[dict]:
    """The tasks' answers; a task that crashed counts as a failed conversion."""
    answers = []
    for ref in refs:
        try:
            answers.append(ray.get(ref))
        except Exception as e:  # noqa: BLE001 - reported on the file, never raised
            logger.error("Document conversion task crashed", error=str(e))
            answers.append({"error": CONVERSION_FAILED})
    return answers


async def convert_file_objects(file_object_ids: List[str], mode: ConversionMode,
                               dataset_id: Optional[str], token: Optional[str],
                               correlation_id: Optional[str], deadline: float,
                               claims: Optional[Dict[str, Any]], grant: str) -> List[FileOutcome]:
    """Convert the FileObjects' PDFs, from the cache when possible.

    A file that cannot be converted (not a PDF, unreadable, too many pages, or
    the vision model failed on every page) gets its error in its outcome; every
    other problem raises ServiceError for the whole request.
    """
    dataset_id = check_dataset_id(dataset_id)
    resolved = await _resolve(file_object_ids, token, dataset_id, correlation_id, claims, grant)
    file_errors = {f.file_object_id: f for f in resolved if f.error is not None}
    files = [f for f in resolved if f.error is None]

    keys = [cache_key(f.sha256, mode) for f in files]
    distinct = list(dict.fromkeys(keys))
    cached = await asyncio.gather(*(asyncio.to_thread(get_cached, k) for k in distinct))
    results: Dict[str, ConvertResult] = {k: r for k, r in zip(distinct, cached) if r is not None}
    errors: Dict[str, str] = {}

    # One task per distinct content: two ids for the same bytes are converted once.
    pending = {k: f for k, f in zip(keys, files) if k not in results}
    if pending:
        if not await asyncio.to_thread(ray_client.ensure_connection):
            logger.error("Ray cluster unavailable, cannot convert documents")
            raise ServiceError("RAY_UNAVAILABLE",
                               "Ray cluster is currently unavailable. Please retry shortly.")
        refs = await asyncio.to_thread(lambda: [
            convert_document_task.remote(f.path, mode.value, k, f.file_object_id)
            for k, f in pending.items()
        ])
        remaining = max(0.0, deadline - time.monotonic())
        _, not_ready = await asyncio.to_thread(ray.wait, refs, num_returns=len(refs),
                                               timeout=remaining)
        if not_ready:
            # The tasks go on and fill the cache: a retry is served from it.
            logger.warning("Document conversion exceeded the request timeout",
                           unfinished=len(not_ready), timeout_seconds=request_timeout_seconds())
            raise ServiceError(
                "CONVERSION_TIMEOUT",
                f"The conversion takes longer than {request_timeout_seconds():.0f} s. It goes on: "
                f"retry later and finished files are served from the cache.",
                context={"timeoutSeconds": request_timeout_seconds()})
        for key, answer in zip(pending, await asyncio.to_thread(_collect, refs)):
            if answer.get("result") is not None:
                results[key] = ConvertResult.model_validate(answer["result"])
            else:
                errors[key] = answer.get("error") or CONVERSION_FAILED

    outcomes = {f.file_object_id: FileOutcome(file_object_id=f.file_object_id, sha256=f.sha256,
                                              result=results.get(k), error=errors.get(k))
                for k, f in zip(keys, files)}
    for file_object_id, f in file_errors.items():
        outcomes[file_object_id] = FileOutcome(file_object_id=file_object_id, sha256=f.sha256,
                                               error=f.error.message)
    return [outcomes[f.file_object_id] for f in resolved]


def _check_file_count(count: int) -> None:
    if count > max_files():
        raise ServiceError("TOO_MANY_FILES",
                           f"{count} files requested; at most {max_files()} per request",
                           context={"requested": count, "max": max_files()})


def _log_outcomes(endpoint: str, mode: ConversionMode, outcomes: List[FileOutcome],
                  claims: Optional[Dict[str, Any]], started: float) -> None:
    logger.info("Converted documents", endpoint=endpoint, mode=mode.value,
                files=len(outcomes), failed=sum(o.error is not None for o in outcomes),
                seconds=round(time.monotonic() - started, 1),
                user_id=(claims or {}).get("sub"), client_id=(claims or {}).get("azp"))


AP_EXAMPLE = {
    "ap": {
        "nodes": [
            {"id": "6f1c2a4e-0b7d-4c1e-9a52-3d1f0e8b7a10", "labels": ["Analytical_Pattern"],
             "properties": {"name": "Document keywords"}},
            {"id": "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11",
             "labels": ["Document_Convert_Operator", "Operator"],
             "properties": {"name": "Convert to Markdown", "mode": "quality",
                            "inputs": [{"name": "fileObjectIds", "type": "array",
                                        "wiring": "parameter"},
                                       {"name": "datasetId", "type": "string",
                                        "wiring": "parameter"}],
                            "outputs": [{"name": "markdown", "type": "array"}]}},
            {"id": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e",
             "labels": ["Keyword_Matching_Operator", "Operator"],
             "properties": {"name": "Keyword matching", "method": "hybrid"}},
            {"id": "e7a4c1b9-3d6f-4e2a-9b5c-1f8d0e6a7b14", "labels": ["ResultType", "array"],
             "properties": {"name": "markdown"}},
        ],
        "edges": [
            {"from": "6f1c2a4e-0b7d-4c1e-9a52-3d1f0e8b7a10",
             "to": "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11", "labels": ["consist_of"]},
            {"from": "6f1c2a4e-0b7d-4c1e-9a52-3d1f0e8b7a10",
             "to": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e", "labels": ["consist_of"]},
            {"from": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e",
             "to": "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11", "labels": ["follows"]},
            {"from": "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11",
             "to": "e7a4c1b9-3d6f-4e2a-9b5c-1f8d0e6a7b14", "labels": ["output"]},
            {"from": "e7a4c1b9-3d6f-4e2a-9b5c-1f8d0e6a7b14",
             "to": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e", "labels": ["input"]},
        ],
    },
    "state": {
        "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11": {"inputs": {
            "fileObjectIds": ["5b2d8f17-9c4e-4a63-8d1b-7e0f2a6c9d13"],
            "datasetId": "0c9b7e65-2f3a-4d18-b6e4-9a1c5d7e8f12"}},
        "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e": {"inputs": {
            "candidates": ["Integration", "Partial fractions"], "k": 10}},
    },
}

ERRORS = """
## Errors
A file that cannot be converted does not fail the request: it gets an `error`
on that file only, and the other files are converted. That is a file that is
not a PDF (NOT_A_PDF), cannot be opened (PDF_UNREADABLE), has more than
DOCUMENT_MAX_PAGES pages (PDF_TOO_MANY_PAGES), or that the vision model could
not transcribe at all. Everything else fails the request:

* **400**: a node is not a FileObject, or a file lies outside the dataset
  storage or the named dataset
* **401** / **403**: missing or invalid token, missing role, missing grant on
  a file's dataset (DATASET_GRANT_REQUIRED), or MoMa refused access
* **404**: a FileObject is unknown or not visible to the caller, or its file is
  missing on storage
* **422**: malformed request or AP, or more than DOCUMENT_MAX_FILES files
* **424**: MoMa or the Gateway (grant check) unreachable or failing
* **503**: Ray, the identity provider or the dataset storage unavailable
* **504**: DOCUMENT_REQUEST_TIMEOUT_SECONDS (240) exceeded. The conversion goes
  on and fills the cache, so a retry is answered from it

Errors are DataGEMS error objects (`source`, `code`, `visibility`, `message`,
`context`, `correlationId`, `causes`); MoMa's own error is in `causes`. The
codes are listed under Status & Error Codes in the documentation.

The first failing FileObject, in request order, gives the error.
"""


CONVERT4AP_DESCRIPTION = """
The document conversion operator of an Analytical Pattern, as the AP Generator
builds it: the body is the plan, `{ap, state}`.

Reads the `Document_Convert_Operator` node. Its inputs come from
`state[<operator id>].inputs` first, else from the AP:

* `mode`: "quality" (the default) or "fast"; else the operator's `mode` property;
* `fileObjectIds`: the files to convert; else the ids of the `cr:FileObject`
  nodes linked to the operator by `input`;
* `datasetId`: optional, the files must then belong to it; else the
  `sc:Dataset` node distributing the files, or the AP's only one.

Fills the Markdown `ResultType` node, the operator's `output` with property
`name` "markdown", which the AP Generator creates between this operator and
the next one. Its `value` becomes a list with one entry per file, in request
order:

* `{fileObjectId, markdown, pages, model, fallbackPages, sha256}`:
  `fallbackPages` lists the pages that kept the PDF's text layer after the
  vision model failed on them;
* or `{fileObjectId, error, sha256}`, when that file could not be converted
  (`sha256` is left out when the file was not read).

The caller needs `dg_ds-search` on the dataset of every file (keyword
matching searches the content; the user does not get the document), unless
it holds `dg_admin`, `dg_system` or `dg_dataset-curator`.

Every other node, edge and property, and `state`, is returned unchanged.
""" + ERRORS


@router.post("/convert4ap", description=CONVERT4AP_DESCRIPTION,
             responses={200: {"content": {"application/json": {"example": AP_EXAMPLE}}}})
async def convert4ap(
    request: Request,
    payload: Dict[str, Any] = Body(..., examples=[AP_EXAMPLE]),
    claims: Optional[Dict[str, Any]] = Depends(require_document_access),
    token: Optional[str] = Depends(bearer_token),
) -> JSONResponse:
    """The document conversion operator of an Analytical Pattern."""
    started = time.monotonic()
    try:
        ap = parse_convert_ap(payload)
    except APError as e:
        raise ServiceError("INVALID_AP", str(e))
    _check_file_count(len(ap.file_object_ids))

    outcomes = await convert_file_objects(
        ap.file_object_ids, ap.mode, ap.dataset_id, token,
        correlation_id(request), started + request_timeout_seconds(), claims, convert4ap_grant())
    write_entries(ap.output, [
        converted_entry(o.file_object_id, o.result, o.sha256) if o.result is not None
        else error_entry(o.file_object_id, o.error or CONVERSION_FAILED, o.sha256)
        for o in outcomes
    ])
    _log_outcomes("convert4ap", ap.mode, outcomes, claims, started)
    return JSONResponse(payload)


class ConvertRequest(BaseModel):
    """
    Convert PDF FileObjects of a dataset to Markdown.

    ## Attributes
    * **fileObjectIds**: the FileObjects, 1 to DOCUMENT_MAX_FILES (20)
    * **mode**: "quality" (default) reads every page with a vision model:
      scans, handwriting and formulas as LaTeX, several seconds per page.
      "fast" reads the PDF's text on the CPU, with OCR for scanned pages:
      about a second per document, but no handwriting and no LaTeX
    * **datasetId**: optional; the files must then belong to this dataset

    ## Example
    ```json
    {"fileObjectIds": ["5b2d8f17-9c4e-4a63-8d1b-7e0f2a6c9d13"], "mode": "quality"}
    ```
    """
    fileObjectIds: List[str] = Field(min_length=1)
    mode: ConversionMode = ConversionMode.QUALITY
    datasetId: Optional[str] = None


class ConvertedFile(BaseModel):
    """
    One converted FileObject: its Markdown, or the error.

    ## Attributes
    * **fileObjectId**: the FileObject
    * **markdown**: the document as Markdown, with LaTeX math in quality mode
    * **pages**: number of pages
    * **model**: the vision model, or "" in fast mode
    * **fallbackPages**: pages that kept the PDF's text layer after the vision model failed on them
    * **sha256**: of the file's content, or null when the file was not read (not a PDF)
    * **error**: why the file could not be converted, or null
    """
    fileObjectId: str
    markdown: Optional[str] = None
    pages: Optional[int] = None
    model: Optional[str] = None
    fallbackPages: List[int] = Field(default_factory=list)
    sha256: Optional[str] = None
    error: Optional[str] = None


class ConvertResponse(BaseModel):
    """The converted FileObjects, in request order."""
    files: List[ConvertedFile]


CONVERT_DESCRIPTION = """
Convert PDF FileObjects to Markdown without an Analytical Pattern.

Same lookup, conversion, cache and errors as /documents/convert4ap, but the
Markdown goes back to the caller, so the caller needs `dg_ds-download` on the
dataset of every file (or `dg_admin`, `dg_system`, `dg_dataset-curator`).
""" + ERRORS


@router.post("/convert", description=CONVERT_DESCRIPTION)
async def convert(
    request: Request,
    body: ConvertRequest,
    claims: Optional[Dict[str, Any]] = Depends(require_document_access),
    token: Optional[str] = Depends(bearer_token),
) -> ConvertResponse:
    """Convert PDF FileObjects to Markdown without an Analytical Pattern."""
    started = time.monotonic()
    file_object_ids = list(dict.fromkeys(body.fileObjectIds))
    _check_file_count(len(file_object_ids))
    outcomes = await convert_file_objects(
        file_object_ids, body.mode, body.datasetId, token,
        correlation_id(request), started + request_timeout_seconds(), claims, convert_grant())
    _log_outcomes("convert", body.mode, outcomes, claims, started)
    return ConvertResponse(files=[
        ConvertedFile(
            fileObjectId=o.file_object_id,
            sha256=o.sha256,
            error=o.error,
            **({} if o.result is None else {
                "markdown": o.result.markdown, "pages": o.result.pages,
                "model": o.result.model, "fallbackPages": o.result.fallback_pages}),
        )
        for o in outcomes
    ])
