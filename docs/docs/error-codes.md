# Status & Error Codes

This page documents the status codes and error messages that may be returned by the Dataset Profiler API.

## Error responses

Every `4XX` and `5XX` response has a JSON body in the common DataGEMS error format ([dg-feature-tracking#9](https://github.com/datagems-eosc/dg-feature-tracking/issues/9)):

```json
{
  "source": "dg-dataset-profiler",
  "code": "FILE_OBJECT_NOT_FOUND",
  "visibility": "user",
  "message": "FileObject 5b2d8f17-… was not found, or the caller may not see it",
  "context": { "fileObjectId": "5b2d8f17-…" },
  "correlationId": "4f0c2a…",
  "causes": [
    { "statusCode": 404, "source": "moma-management", "code": "…", "visibility": "user", "message": "…" }
  ],
  "detail": "FileObject 5b2d8f17-… was not found, or the caller may not see it"
}
```

| Field | Meaning |
|---|---|
| `source` | Always `dg-dataset-profiler` |
| `code` | Stable error code, listed below. Codes are never renamed or reused, so callers may build logic on them |
| `visibility` | `user`: the message is written for end users and the UI may show it as is. `system`: for integrators and operators; the UI shows a generic message |
| `message` | Short description in English |
| `context` | Optional structured details: the FileObject or dataset id, limits, the invalid fields |
| `correlationId` | The request's log id: the caller's `x-tracking-correlation` header, or a new id. Also returned in that response header. Quote it when reporting a problem |
| `causes` | When a called service failed (MoMa): its error object with its `statusCode`, then its own `causes`. The last entry is the initial cause. A body that is not an error object is never copied; an `UPSTREAM_ERROR` entry is added instead |
| `detail` | The response body from before the common format, kept for existing callers: the message, or for `VALIDATION_ERROR` FastAPI's list of field errors |

Error bodies never contain stack traces, exception text, hosts, paths or tokens. Those go to the logs under the `correlationId`.

The HTTP status stays the main signal: `400`/`422` invalid request, `401` missing or invalid token, `403` not allowed, `404` not found, `424` MoMa failed, `500` unexpected error, `503` a dependency or setting is unavailable, `504` timeout.

## Error codes

### Any endpoint

| Code | Status | Visibility | Meaning | What the caller can do |
|---|---|---|---|---|
| `VALIDATION_ERROR` | 422 | user | The request body, path or query is not valid. `context.errors` lists the fields (`field`, `message`). | Fix the listed fields and send the request again. |
| `ROUTE_NOT_FOUND` | 404 | system | No endpoint has this path. | Check the path and the service's base URL. |
| `METHOD_NOT_ALLOWED` | 405 | system | The endpoint exists but not for this HTTP method. | Use the method the API reference gives. |
| `SERVICE_NOT_CONFIGURED` | 503 | system | A setting this request needs is missing on the deployment (MoMa or Gateway URL, identity provider or dataset storage). | Report it with the correlationId: the deployment must be fixed. |
| `INTERNAL_ERROR` | 500 | system | An unexpected error. Its details are in the logs. | Retry; if it persists, report it with the correlationId. |
| `HTTP_ERROR` | any | system | Any other error status not covered by a code on this page (the response's own status applies). | Read the message. |

### Profiling (`/profiler`)

| Code | Status | Visibility | Meaning | What the caller can do |
|---|---|---|---|---|
| `UNAUTHENTICATED` | 401 | system | The token is missing or invalid. | Send a valid access token in the `Authorization: Bearer` header. |
| `FORBIDDEN` | 403 | system | The token is not allowed to call these endpoints, or none was sent. | Call with a token of an allowed client. |
| `RAY_UNAVAILABLE` | 503 | system | The Ray cluster that runs profiling and conversion is unavailable. The API reconnects on its own. | Retry shortly. |
| `PROFILE_NOT_FOUND` | 404 | system | No profile for this job id: the job is unknown, still running or failed. | Check `/profiler/job_status/{id}` and retry once it is ready. |
| `CDD_PROFILE_NOT_FOUND` | 404 | system | `update_metadata`: the dataset has no CDD profile. It was never profiled, or its profile file is gone. | Profile the dataset first; the CDD profile is written when the heavy profile completes. |
| `CDD_PROFILE_UNREADABLE` | 500 | system | `update_metadata`: the dataset's CDD profile file is not a JSON object. The path is in the logs. | Report it with the correlationId; re-profiling the dataset writes the file again. |
| `INVALID_DATASET_ID` | 422 | user | `update_metadata`: the dataset id is not a UUID. | Send the dataset's UUID. |

### Document conversion (`/documents`)

| Code | Status | Visibility | Meaning | What the caller can do |
|---|---|---|---|---|
| `AUTH_TOKEN_MISSING` | 401 | system | No bearer token was sent. | Send an access token in the `Authorization: Bearer` header. |
| `AUTH_TOKEN_INVALID` | 401 | system | The token's signature, issuer, audience or expiry is not valid. | Get a new token for this environment's realm and audience. |
| `AUTH_ROLE_REQUIRED` | 403 | user | The caller has none of the roles allowed to convert documents. `context.roles` lists them. | Ask an administrator for one of the roles. |
| `AUTH_UNAVAILABLE` | 503 | system | The identity provider's signing keys cannot be fetched. | Retry shortly. |
| `INVALID_AP` | 422 | system | The Analytical Pattern has no single `Document_Convert_Operator`, or its inputs and outputs do not match. | Fix the AP; the message names the problem. |
| `TOO_MANY_FILES` | 422 | user | More files than `DOCUMENT_MAX_FILES` in one request. `context` has `requested` and `max`. | Split the files over several requests. |
| `INVALID_DATASET_ID` | 422 | user | The dataset id is not a UUID. | Send the dataset's UUID. |
| `FILE_OBJECT_NOT_FOUND` | 404 | user | The FileObject does not exist, or the caller may not see it. MoMa's error, if any, is in `causes`. | Check the id and the caller's access to the dataset. |
| `FILE_OBJECT_ACCESS_DENIED` | 403 | user | MoMa refused the caller access to the FileObject. MoMa's error, if any, is in `causes`. | Ask for access to the dataset. |
| `DATASET_GRANT_REQUIRED` | 403 | user | The caller lacks the context grant this endpoint needs on the dataset of a requested file: `dg_ds-download` for `/documents/convert`, `dg_ds-search` for `/documents/convert4ap`. `context` has `grant` and the `datasetIds` without it. Callers with `dg_admin`, `dg_system` or `dg_dataset-curator` are not checked. | Ask the dataset's owner for the grant. |
| `NOT_A_FILE_OBJECT` | 400 | user | The id names a node that is not a `cr:FileObject`. | Send the id of a FileObject. |
| `NOT_A_PDF` | (file) | user | The FileObject is not a PDF; only PDFs are converted. Reported on that file only (see below). | Nothing, or send PDF FileObjects only. |
| `FILE_NOT_ON_STORAGE` | 400 | user | The FileObject's `contentUrl` is not a file on the dataset storage, or lies outside it. | Only files uploaded to a DataGEMS dataset can be converted. |
| `FILE_NOT_IN_DATASET` | 400 | user | The FileObject is not a file of the named dataset. | Name the dataset that holds the file, or leave the dataset out. |
| `FILE_MISSING_ON_STORAGE` | 404 | user | The FileObject's file is missing on the dataset storage. | Report it: the dataset's files are incomplete. |
| `PDF_UNREADABLE` | (file) | user | The PDF cannot be opened. Reported on that file only (see below). | Check the file; it may be damaged or encrypted. |
| `PDF_TOO_MANY_PAGES` | (file) | user | The PDF has more pages than `DOCUMENT_MAX_PAGES`. Reported on that file only (see below). | Split the document. |
| `CONVERSION_TIMEOUT` | 504 | user | The conversion takes longer than the request timeout (`context.timeoutSeconds`). It goes on and fills the cache. | Retry later: finished files are then served from the cache. |
| `MOMA_UNREACHABLE` | 424 | system | MoMa could not be reached to look the FileObjects up. | Retry shortly. |
| `MOMA_ERROR` | 424 | system | MoMa answered with an error or an unreadable answer. `causes` holds MoMa's error. | See `causes`; retry if MoMa was unavailable. |
| `GATEWAY_UNREACHABLE` | 424 | system | The Gateway could not be reached to check the caller's dataset grants. | Retry shortly. |
| `GATEWAY_ERROR` | 424 | system | The Gateway answered the grant check with an error or an unreadable answer. `causes` holds the Gateway's error. | See `causes`; retry if the Gateway was unavailable. |
| `RAY_UNAVAILABLE` | 503 | system | As for `/profiler`. | Retry shortly. |

A file that cannot be converted does not fail the request: a file that is not a PDF (`NOT_A_PDF`), cannot be opened (`PDF_UNREADABLE`), has too many pages (`PDF_TOO_MANY_PAGES`), or that the vision model could not transcribe at all. The request answers 200, and the file's message is in its entry's `error`: in the `value` list of the Markdown `ResultType` node (`convert4ap`), or in `files` (`convert`). The other files are converted.

## Job Status Codes

The following status codes are returned by the `/profiler/job_status/{profile_job_id}` endpoint:

| Status | Description |
|--------|-------------|
| SUBMITTING | The job is being submitted to the processing queue |
| STARTING | The job has been accepted and is starting |
| LIGHT_PROFILE_READY | The light profile (basic metadata and distributions) is ready |
| HEAVY_PROFILES_READY | The heavy profile (including record sets) is ready |
| FAILED | The job has failed |

## Runner Status Codes

The following status codes are returned by the `/profiler/runner_status/{profile_job_id}` endpoint:

| Status | Description |
|--------|-------------|
| pending | The job is waiting to be processed |
| in_progress | The job is currently being processed |
| completed | The job has completed successfully |
| failed | The job has failed |
| unknown | The job ID is not recognized |

## Examples

### 422 Validation error

```json
{
  "source": "dg-dataset-profiler",
  "code": "VALIDATION_ERROR",
  "visibility": "user",
  "message": "The request is not valid.",
  "context": { "errors": [ { "field": "profile_specification.name", "message": "Field required" } ] },
  "correlationId": "9b1e…",
  "causes": [],
  "detail": [ { "loc": ["body", "profile_specification", "name"], "msg": "Field required", "type": "missing" } ]
}
```

### 503 Ray unavailable

```json
{
  "source": "dg-dataset-profiler",
  "code": "RAY_UNAVAILABLE",
  "visibility": "system",
  "message": "Ray cluster is currently unavailable. Please retry shortly.",
  "correlationId": "2c7d…",
  "causes": [],
  "detail": "Ray cluster is currently unavailable. Please retry shortly."
}
```

Returned by `POST /profiler/trigger_profile`, `GET /profiler/runner_status/{profile_job_id}` and the document endpoints. The API stays up and reconnects to Ray on its own, so a retry shortly after usually succeeds.

## Troubleshooting


### "No profile found" Error

If you receive `PROFILE_NOT_FOUND` when trying to retrieve a profile:

1. Check the job status using the `/profiler/job_status/{profile_job_id}` endpoint
2. If the status is not "LIGHT_PROFILE_READY" or "HEAVY_PROFILES_READY", wait for the job to complete
3. If the job status is "FAILED", check the logs for more information

### Invalid Profile Specification

If you receive a `422` validation error:

1. Ensure all required fields are present in the profile specification
2. Check that field values are of the correct type
3. Verify that each entry in `data_connectors` is valid (e.g. a `RawDataPath` connector points to a valid `dataset_id`)

## Logging

Every log line of a request carries its `correlation_id`, the `correlationId` of the error response. Search the logs for it to find the full details of an error. The logging level can be configured in the service configuration file.

## Support

If you encounter persistent issues that cannot be resolved using this documentation, please contact the DataGEMS support team or open an issue on the [GitHub repository](https://github.com/datagems-eosc/dg-dataset-profiler/issues).
