"""Turn a FileObject id into a local PDF path, through MoMa, with the caller's token.

This is the interim answer to "FileObject id to path" agreed for the MathE
keywords flow: the profiler resolves the ids itself. A generic AP operator
that does it for every service is the long-term plan and will replace this
module, so everything about resolution stays here.

* MoMa's ``GET /nodes/{id}`` is called with the incoming bearer token, so MoMa
  checks the caller's grants (``dg_ds-browse`` on the parent dataset) and
  answers 404 when the node is unknown or not visible.
* Only the ``contentUrl`` MoMa returns is read, never one sent in the request.
* The path must lie under the dataset storage (``DATA_ROOT_PATH``) and, when the
  request names the dataset, under that dataset's folder.
* Lookup is in two steps, so that the caller's dataset grant is checked
  (``dataset_grants``) after the file's dataset is known and before the file
  is read: ``locate_file_object``, then ``read_located``.
* A file that is not a PDF, cannot be opened or has too many pages is a problem
  of that file only (``FILE_ERROR_CODES``): it is returned on the file, and the
  caller reports it on that file while the other files are converted. It is
  still located first, so its dataset and the caller's grant are checked like
  any other file's. Every other problem fails the request.
"""

import os
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Optional
from urllib.parse import quote

import pymupdf
import requests

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.document_processing.service import max_pages
from dataset_profiler.errors import CORRELATION_HEADER, ServiceError, upstream_causes
from dataset_profiler.storage import DEFAULT_S3_MOUNT, s3_mount
from dataset_profiler.utilities import file_sha256

MOMA_TIMEOUT_SECONDS = 30
MOMA_SOURCE = "moma-management"

PDF_MIME_TYPE = "application/pdf"
FILE_OBJECT_LABEL = "cr:FileObject"

# Problems of one file: reported on that file, and the other files are still converted.
FILE_ERROR_CODES = frozenset({"NOT_A_PDF", "PDF_UNREADABLE", "PDF_TOO_MANY_PAGES"})


class FileObjectError(ServiceError):
    """A FileObject that cannot be converted: an error code of ``dataset_profiler.errors``."""


@dataclass
class LocatedFile:
    file_object_id: str
    path: str
    # The dataset folder the file lies in, or None when it is not a dataset id.
    dataset_id: Optional[str]
    recorded_sha256: Optional[str] = None
    # Set when the file cannot be converted (a FILE_ERROR_CODES error); it is then not read.
    error: Optional[FileObjectError] = None


@dataclass
class ResolvedFile:
    file_object_id: str
    path: str
    pages: Optional[int]
    # Of the file's bytes, not the node's property: a profile can be stale.
    # None when the file was not read (not a PDF).
    sha256: Optional[str]
    # Set when this file cannot be converted (a FILE_ERROR_CODES error).
    error: Optional[FileObjectError] = None


def moma_api_url() -> str:
    """MoMa's base URL for this environment, set by the deploy repo (no default)."""
    url = os.environ.get("MOMA_API_URL")
    if not url:
        logger.error("MOMA_API_URL is not set, FileObjects cannot be looked up")
        raise FileObjectError("SERVICE_NOT_CONFIGURED", "The service is not configured to reach MoMa")
    return url.rstrip("/")


def dataset_root() -> Optional[str]:
    """The dataset storage, ``/s3/dataset/`` in dev and prod (DATA_ROOT_PATH)."""
    return os.environ.get("DATA_ROOT_PATH") or None


def node_url(file_object_id: str) -> str:
    # The form in-dataset-discovery uses (text2sql4ap_service._moma_node_url).
    return f"{moma_api_url()}/api/nodes/{quote(file_object_id, safe='')}"


def fetch_node(file_object_id: str, token: Optional[str],
               correlation_id: Optional[str] = None) -> dict:
    """The FileObject's MoMa node, as the caller may see it."""
    headers = {"accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if correlation_id:
        headers[CORRELATION_HEADER] = correlation_id
    try:
        response = requests.get(node_url(file_object_id), headers=headers,
                                timeout=MOMA_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        logger.error("MoMa unreachable", file_object_id=file_object_id, error=str(e))
        raise FileObjectError("MOMA_UNREACHABLE",
                              "MoMa could not be reached to look up the FileObjects",
                              context={"fileObjectId": file_object_id})

    context = {"fileObjectId": file_object_id}
    if not response.ok:
        causes = upstream_causes(response.status_code, _json_or_none(response), MOMA_SOURCE)
        if response.status_code == 404:
            raise FileObjectError(
                "FILE_OBJECT_NOT_FOUND",
                f"FileObject {file_object_id} was not found, or the caller may not see it",
                context=context, causes=causes)
        if response.status_code == 403:
            raise FileObjectError("FILE_OBJECT_ACCESS_DENIED",
                                  f"MoMa refused access to FileObject {file_object_id}",
                                  context=context, causes=causes)
        logger.error("MoMa error while looking up a FileObject", file_object_id=file_object_id,
                     status_code=response.status_code, response_text=response.text[:500])
        raise FileObjectError("MOMA_ERROR", f"MoMa answered {response.status_code} for FileObject "
                                            f"{file_object_id}", context=context, causes=causes)
    node = _json_or_none(response)
    if not isinstance(node, dict):
        raise FileObjectError(
            "MOMA_ERROR", f"MoMa returned an unreadable answer for FileObject {file_object_id}",
            context=context, causes=upstream_causes(response.status_code, None, MOMA_SOURCE))
    return node


def _json_or_none(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return None


def content_url_of(file_object_id: str, node: dict) -> str:
    """The FileObject's contentUrl; 400 unless the node is a FileObject with one."""
    if FILE_OBJECT_LABEL not in (node.get("labels") or []):
        raise FileObjectError("NOT_A_FILE_OBJECT", f"Node {file_object_id} is not a FileObject",
                              context={"fileObjectId": file_object_id})
    content_url = (node.get("properties") or {}).get("contentUrl")
    if not isinstance(content_url, str) or not content_url:
        raise FileObjectError("FILE_NOT_ON_STORAGE",
                              f"FileObject {file_object_id} has no file on the dataset storage",
                              context={"fileObjectId": file_object_id})
    return content_url


def not_a_pdf(file_object_id: str, node: dict) -> Optional[FileObjectError]:
    """The NOT_A_PDF error of a FileObject that is not a PDF, or None for a PDF."""
    properties = node.get("properties") or {}
    encoding = properties.get("encodingFormat")
    content_url = properties.get("contentUrl")
    if encoding == PDF_MIME_TYPE and isinstance(content_url, str) and content_url.lower().endswith(".pdf"):
        return None
    return FileObjectError(
        "NOT_A_PDF", f"FileObject {file_object_id} is not a PDF (encodingFormat {encoding!r}); "
                     f"only PDFs are converted",
        context={"fileObjectId": file_object_id, "encodingFormat": encoding})


def _under(path: str, folder: str) -> bool:
    return os.path.commonpath([path, folder]) == folder


def local_path(file_object_id: str, content_url: str, dataset_id: Optional[str] = None) -> str:
    """The real local path of a contentUrl, confined to the dataset storage.

    ``s3://X`` is ``/s3/X``, as for the Gateway. A mounted path (``/s3/...``),
    which older profiles store, is taken as it is. Symlinks are resolved first.
    """
    root = dataset_root()
    if root is None:
        logger.error("DATA_ROOT_PATH is not set, FileObjects cannot be read")
        raise FileObjectError("SERVICE_NOT_CONFIGURED",
                              "The dataset storage is not configured on this deployment")

    if content_url.startswith("s3://"):
        path = f"{s3_mount()}/{content_url[len('s3://'):]}"
    elif content_url.startswith(f"{DEFAULT_S3_MOUNT}/"):
        path = s3_mount() + content_url[len(DEFAULT_S3_MOUNT):]
    elif content_url.startswith("/"):
        path = content_url
    else:
        raise FileObjectError("FILE_NOT_ON_STORAGE",
                              f"FileObject {file_object_id} has no path on the dataset storage",
                              context={"fileObjectId": file_object_id})
    if ".." in PurePosixPath(path).parts:
        raise FileObjectError("FILE_NOT_ON_STORAGE",
                              f"FileObject {file_object_id} is outside the dataset storage",
                              context={"fileObjectId": file_object_id})

    real = os.path.realpath(path)
    allowed = os.path.realpath(root)
    if dataset_id is not None:
        allowed = os.path.realpath(os.path.join(allowed, dataset_id))
    if not _under(real, allowed):
        where = f"dataset {dataset_id}" if dataset_id else "the dataset storage"
        if dataset_id is not None:
            raise FileObjectError("FILE_NOT_IN_DATASET",
                                  f"FileObject {file_object_id} is not a file of {where}",
                                  context={"fileObjectId": file_object_id, "datasetId": dataset_id})
        raise FileObjectError("FILE_NOT_ON_STORAGE",
                              f"FileObject {file_object_id} is not a file of {where}",
                              context={"fileObjectId": file_object_id})
    return real


def inspect_pdf(file_object_id: str, path: str) -> tuple[int, str]:
    """Pages and content hash of the PDF: 404 when missing, 400 when unreadable or too long."""
    if not os.path.isfile(path):
        raise FileObjectError("FILE_MISSING_ON_STORAGE",
                              f"The file of FileObject {file_object_id} is missing on storage",
                              context={"fileObjectId": file_object_id})
    try:
        with pymupdf.open(path) as doc:
            pages = doc.page_count
    except Exception as e:  # noqa: BLE001 - reported as an unreadable PDF
        logger.warning("PDF cannot be opened", file_object_id=file_object_id, error=str(e))
        raise FileObjectError("PDF_UNREADABLE",
                              f"The PDF of FileObject {file_object_id} cannot be opened",
                              context={"fileObjectId": file_object_id})
    if pages > max_pages():
        raise FileObjectError("PDF_TOO_MANY_PAGES",
                              f"The PDF of FileObject {file_object_id} has {pages} pages; "
                              f"at most {max_pages()} are accepted",
                              context={"fileObjectId": file_object_id, "pages": pages,
                                       "maxPages": max_pages()})
    return pages, file_sha256(path)


def check_dataset_id(dataset_id: Optional[str]) -> Optional[str]:
    """The dataset id as a canonical UUID; it becomes part of a path."""
    if dataset_id is None:
        return None
    try:
        return str(uuid.UUID(str(dataset_id)))
    except ValueError:
        raise FileObjectError("INVALID_DATASET_ID", f"Dataset id {dataset_id!r} is not a UUID",
                              context={"datasetId": str(dataset_id)})


def dataset_of(path: str) -> Optional[str]:
    """The dataset a local path belongs to: its first folder under the dataset storage."""
    relative = PurePosixPath(os.path.relpath(path, os.path.realpath(dataset_root() or "/")))
    if not relative.parts or relative.parts[0] in (".", ".."):
        return None
    try:
        return str(uuid.UUID(relative.parts[0]))
    except ValueError:
        return None


def locate_file_object(file_object_id: str, token: Optional[str],
                       dataset_id: Optional[str] = None,
                       correlation_id: Optional[str] = None) -> LocatedFile:
    """Look the FileObject up in MoMa: its file's local path and dataset. Blocking.

    A file that is not a PDF is located all the same, so that its dataset is
    checked, and carries its NOT_A_PDF error.
    """
    node = fetch_node(file_object_id, token, correlation_id)
    content_url = content_url_of(file_object_id, node)
    path = local_path(file_object_id, content_url, dataset_id)
    return LocatedFile(file_object_id=file_object_id, path=path, dataset_id=dataset_of(path),
                       recorded_sha256=(node.get("properties") or {}).get("sha256"),
                       error=not_a_pdf(file_object_id, node))


def read_located(located: LocatedFile) -> ResolvedFile:
    """Open the located PDF: pages and content hash. Blocking: run it in a thread.

    A file that cannot be converted (FILE_ERROR_CODES) is returned with its
    error; every other problem is raised.
    """
    if located.error is not None:
        return ResolvedFile(file_object_id=located.file_object_id, path=located.path,
                            pages=None, sha256=None, error=located.error)
    try:
        pages, sha256 = inspect_pdf(located.file_object_id, located.path)
    except FileObjectError as e:
        if e.code not in FILE_ERROR_CODES:
            raise
        sha256 = file_sha256(located.path) if os.path.isfile(located.path) else None
        return ResolvedFile(file_object_id=located.file_object_id, path=located.path,
                            pages=None, sha256=sha256, error=e)
    if located.recorded_sha256 and located.recorded_sha256 != sha256:
        logger.warning("FileObject content differs from its profile's sha256",
                       file_object_id=located.file_object_id,
                       profile_sha256=located.recorded_sha256, sha256=sha256)
    return ResolvedFile(file_object_id=located.file_object_id, path=located.path, pages=pages,
                        sha256=sha256)
