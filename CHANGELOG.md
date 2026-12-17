# Changelog

## Unreleased

### Changed: `convert4ap` takes the AP Generator's AP, and fails per file

The document conversion operator now reads the Analytical Pattern the AP Generator builds, as agreed in [dg-feature-tracking#1](https://github.com/datagems-eosc/dg-feature-tracking/issues/1). in-dataset-discovery's `/keywordMatching4ap` reads the same shape.

- **One Markdown node for all files.** The operator fills the single `ResultType` it points to with `output`, named `markdown`, that the AP Generator creates between it and the next operator. Its `value` is a list with one entry per file, in request order: `{fileObjectId, markdown, pages, model, fallbackPages, sha256}`, or `{fileObjectId, error, sha256?}`. One `ResultType` per file, with a `fileObjectId` property, is no longer read: such an AP gets 422.
- **The request body is the plan, `{ap, state}`.** `mode`, `fileObjectIds` and `datasetId` are read from `state[<operator id>].inputs` first, and else from the AP as before: the operator's `mode`, the `cr:FileObject` nodes linked by `input` (now in either direction), and the `sc:Dataset` distributing them. `state` comes back unchanged.
- **A file that cannot be converted no longer fails the request.** A file that is not a PDF (`NOT_A_PDF`), cannot be opened (`PDF_UNREADABLE`) or has too many pages (`PDF_TOO_MANY_PAGES`) gets an `error` on its entry, like a file the vision model could not transcribe, and the other files are converted. This holds for `/documents/convert` too, where `sha256` is then `null` for a file that was not read. Such a file is still looked up, and its dataset and the caller's grant checked: a file outside the dataset, unknown, or without the grant still fails the request.

The OpenAPI file in the docs is regenerated with the new example.

## v1.1.0

### Added: `POST /profiler/update_metadata/{dataset_id}`

The profiler's part of editing a dataset's top-level metadata after onboarding ([dg-feature-tracking#3](https://github.com/datagems-eosc/dg-feature-tracking/issues/3)). The `DATASET_METADATA_UPDATE` workflow calls it after MoMa holds the new values. It rewrites the top-level metadata of the dataset's CDD profile file and answers with the file's path, which the workflow passes to Cross-Dataset Discovery's `/update-metadata/`.

- **Only five keys change:** `name`, `headline`, `description`, `keywords` and `field_of_science`. The files in the profile are kept as they are, and the dataset is not profiled again.
- **Same field names as `/trigger_profile`** (`fields_of_science` is written as `field_of_science`). Every field is optional: only the fields sent, and not `null`, are rewritten. Other fields (`license`, `doi`, ...) are ignored, so the caller may send the whole record.
- **Synchronous and idempotent.** The API pod writes the file itself; there is no Ray job to poll. The same request twice gives the same file.
- The file is written to a temporary file that then replaces it, so Cross-Dataset Discovery never reads half of one. Profiling now writes the CDD profile the same way.
- Same authentication as every `/profiler` endpoint.

| Status | Code | When |
|---|---|---|
| `200` | | `{"cdd_profile_path": "..."}`, also when no field was sent (nothing is written) |
| `404` | `CDD_PROFILE_NOT_FOUND` (new) | The dataset has no CDD profile |
| `422` | `INVALID_DATASET_ID` | The dataset id is not a UUID |
| `422` | `VALIDATION_ERROR` | A field has the wrong type, or `name`, `headline` or `description` is empty |
| `500` | `CDD_PROFILE_UNREADABLE` (new) | The profile file is not a JSON object |

If the Redis entry of a profile is missing but the file is at `{CDD_PROFILE_PATH}{dataset_id}.json`, the file is used and the entry is stored again.

**Upgrading.** No configuration change: the API deployments already mount `/s3` and set `CDD_PROFILE_PATH`. The OpenAPI file in the docs is regenerated; it also shows the error object of v1.0.4 now.

### Changed: the document endpoints check the caller's grant on the dataset

The last open item of #47 (A4). Until now `/documents/*` relied on MoMa, which returns a FileObject to anyone who may browse its dataset (`dg_ds-browse`), so browsing was enough to get the file's content. Each endpoint now requires the grant that fits what it returns, as dg-aai advised:

| Endpoint | The caller gets | Grant on every file's dataset |
|---|---|---|
| `/documents/convert` | The Markdown | `dg_ds-download` |
| `/documents/convert4ap` | Keywords (keyword matching searches the Markdown) | `dg_ds-search` |

- The grants are read from the Gateway with the caller's token, one call per request (`GET /api/principal/me/context-grants/dataset`). Grants given through a user group count.
- `dg_admin`, `dg_system` and `dg_dataset-curator` are not checked.
- The check runs before the file is opened. A file outside any dataset folder is refused.
- New codes: `403 DATASET_GRANT_REQUIRED` (`context.grant`, `context.datasetIds`), `424 GATEWAY_UNREACHABLE`, `424 GATEWAY_ERROR` (the Gateway's error in `causes`).

**Upgrading.** Set `GATEWAY_API_URL` on the API deployment (`https://datagems-dev.scayle.es/gw` on dev, as the other services). Without it, callers without a privileged role get `503 SERVICE_NOT_CONFIGURED`. `DOCUMENTS_CONVERT_GRANT` and `DOCUMENTS_CONVERT4AP_GRANT` change the grants. MathE users need `dg_ds-search` on the MathE datasets, directly or through the MathE group.

## v1.0.5 (07/12/2026)

### Changed: `/profiler` requires a verified token and a privileged role

This closes #47. The `/profiler` endpoints now verify the token as the document endpoints do: RS256 signature against the realm's keys, issuer `OIDC_ISSUER_URL`, audience `OIDC_AUDIENCE` and expiry. The token must also carry one of the realm roles `dg_admin`, `dg_system` or `dg_dataset-curator` (`PROFILER_ALLOWED_ROLES`). Up to v1.0.4 the token was decoded without checking its signature and only had to carry `client_id: airflow`, so anyone could forge one.

| Status | Code | When |
|---|---|---|
| `401` | `AUTH_TOKEN_MISSING` | No bearer token (was a `403` from FastAPI) |
| `401` | `AUTH_TOKEN_INVALID` | Malformed, wrongly signed or expired token; wrong issuer or audience |
| `403` | `AUTH_ROLE_REQUIRED` | Valid token without an allowed role (was `client_id` not `airflow`) |
| `503` | `AUTH_UNAVAILABLE`, `SERVICE_NOT_CONFIGURED` | Realm keys unreachable, or `OIDC_ISSUER_URL` not set |

- **`ENABLE_AUTH` is on by default** (was off). `ENABLE_AUTH=false` is for local runs only; it then lets every request in, with or without a token.
- **The only caller is ready.** v1.0.4's shadow check showed it on dev on 07/12/2026: every call of dg-data-workflow's Airflow client (`azp: airflow`, scope `datagems`) carried `dg_system` and the audience `dataset-profiler`.
- **The shadow check is removed**, together with `PROFILER_AUTH_SHADOW`. Refused requests are logged with the reason.
- `scripts/test_api` and `integration_tests` need a real Keycloak token when they run against an API with `ENABLE_AUTH=true`. Their unsigned default token is now refused.

**Upgrading.** The deploy repos already set `OIDC_ISSUER_URL` and `OIDC_AUDIENCE=dataset-profiler`. Dev sets `ENABLE_AUTH: "false"` for testing, and that still turns the check off. Prod sets `ENABLE_AUTH: "true"`. Before deploying there, check that prod's Airflow client holds `dg_system`: run one onboarding on v1.0.4 and read its `Profiler auth shadow check` log line.

## v1.0.4 (03/12/2026)

A patch release for the QA issues #47, #48 and #49. Nothing in it breaks an existing caller:

- Error responses carry the common DataGEMS error object, and they keep `detail`. Statuses are unchanged (#48).
- A file's `contentUrl` and the Dataset's `archivedAt` are `s3://` URLs instead of the profiler's mounted path (#49).
- Every `/profiler` request is also checked, and only logged, against the stricter authentication that #47 will enforce.

**Upgrading.** No setting is required. `S3_MOUNT` (default `/s3`) and `PROFILER_AUTH_SHADOW` (default on) are optional. After deploying, run backfill `F` in each environment to rewrite the `contentUrl` and `archivedAt` values already in MoMa: dry run first, then `--write`.

```bash
python scripts/backfill_profiles.py run --env dev --all --only F
python scripts/backfill_profiles.py run --env dev --all --only F --write --confirm-all
```

### Added: shadow check of the stricter `/profiler` authentication

Issue #47 will make the `/profiler` endpoints verify the token (signature, issuer, audience, expiry) and require `dg_admin`, `dg_system` or `dg_dataset-curator`. Today they only decode the token, unverified, and check `client_id == "airflow"`. Before the switch, every `/profiler` request is also evaluated against the new rule, and the outcome is logged as `Profiler auth shadow check`. The log line holds the caller's `azp`, audience and realm roles, today's decision, the new one and whether it would change. Nothing is enforced and the token is never logged. It runs whenever `OIDC_ISSUER_URL` is set, and `PROFILER_AUTH_SHADOW=false` turns it off. The document endpoints' token check is now the shared `verified_claims`.

### Added: errors in the common DataGEMS format

Every `4XX` and `5XX` response now carries a DataGEMS error object (dg-dataset-profiler#48, dg-feature-tracking#9): `source` (`dg-dataset-profiler`), a stable `code`, `visibility` (`user` or `system`), `message`, optional `context`, `correlationId` and `causes`. This covers FastAPI's own errors too: validation errors (`VALIDATION_ERROR`, with the fields in `context.errors`), unknown routes and unexpected exceptions (`INTERNAL_ERROR`, whose text is logged, never returned). When MoMa fails, its error object is forwarded in `causes`; a MoMa body that is not an error object is not copied. The codes are listed in [Status & Error Codes](docs/docs/error-codes.md).

Not breaking: the body keeps `detail` with the same value as before, and statuses are unchanged. Every request now has a correlation id: the caller's `x-tracking-correlation` header, or a new one. It is returned in that header, logged on every line as `correlation_id`, and forwarded to MoMa.

### Changed: files are named by their `s3://` URL

A FileObject's or FileSet's `contentUrl`, and the Dataset's `archivedAt`, now give the file's URL in the bucket instead of the path where the bucket is mounted on the profiler's pods (dg-dataset-profiler#49):

| Before | Now |
|---|---|
| `/s3/dataset/<id>/stations_list.csv` | `s3://dataset/<id>/stations_list.csv` |
| `/s3/dataset/<id>` (`archivedAt`) | `s3://dataset/<id>` |

`/s3/...` is not a URL: it names a file only on a pod that mounts the bucket at `/s3`. `s3://dataset/<id>` is already the form DMM stores in `archivedAt`. The profiler still reads the files through the mount, and the CDD profile keeps the mounted path in `content_url` and `source_file`, because Cross-Dataset Discovery opens the file there. Database connections (`postgresql://...`) and tables (`<db>.public.<table>`) are unchanged.

`S3_MOUNT` (default `/s3`) says where the bucket is mounted; a file outside it keeps its path, as in local runs. It replaces `DOCUMENT_S3_MOUNT`, which is still read.

Backfill `F` rewrites the mounted paths already stored in MoMa, one `PATCH /nodes/{id}` per node. The ledger keeps the old value, so a rollback restores it. DMM (v0.4.5+), the Gateway's file download and `/documents/convert4ap` read both forms, so nothing waits on the backfill; DMM can accept only `s3://` again once it has run.

## v1.0.3 (01/12/2026)

This section also covers v1.0.2 (01/12/2026). That release renamed `encodingFormats` to `encodingFormat` and fixed the MIME types' language. v1.0.3 added `size`.

### Changed: the dataset's size and formats use schema.org terms

As agreed on moma-management#31, the two totals on the Dataset node use schema.org properties instead of DataGEMS ones:

| v1.0.1 | Now |
|---|---|
| `contentSizeBytes`: 2114922 | `size`: `{"@type": "sc:QuantitativeValue", "value": 2114922, "unitCode": "AD"}` |
| `encodingFormats`: `["application/pdf", "text/csv"]` | `encodingFormat`: `["application/pdf", "text/csv"]` |

- **`size`** is schema.org's `size`, defined for any CreativeWork, a Dataset included. Its value is a `QuantitativeValue` in bytes: `AD` is the UN/CEFACT code for byte. schema.org's `contentSize` is defined only for a file and is text with its unit (`"2010494 B"`), so it does not fit a Dataset. When no file has a size, as for a database-only dataset, `size` is left out; v1.0.1 gave `contentSizeBytes: null`.
- **`encodingFormat`** is schema.org's property with several values, one per format. The value is unchanged: the distinct MIME types of the dataset's files, sorted, or `[]`.

`dg:contentSizeBytes` and `dg:encodingFormats` leave the vocabulary (version 0.8.0) and the context. MoMa stores the size flat, as the number of bytes under `size` (mapping `size: size.value`). It keeps both keys from a fresh profile only once its Dataset schema and mapping list them.

Backfill `E` now writes `size` and `encodingFormat` and removes `contentSizeBytes` and `encodingFormats` from the Dataset nodes where v1.0.1 or the backfill of 30 Nov stored them. The upsert cannot remove a property, so the removal is a `PATCH /nodes/{id}` with null values, checked on read-back. The ledger keeps the old values, so a rollback restores them.

### Fixed: MIME types, file sizes and units are no longer English text

The context's default `"@language": "en"` also applied to `encodingFormat`, `contentSize` and `unitCode`, so in RDF a file's format came out as `"text/csv"@en`. All three are now declared with `"@language": null` and become plain strings. Only the RDF reading changes: the JSON keys and values stay the same.

## v1.0.1 (30/11/2026)

### Changed: the dataset's size is `contentSizeBytes`

The Dataset node's total size, added in v1.0.0 as `contentSize`, is now `contentSizeBytes`. The value is the same: a number of bytes, or `null`. On a file, `contentSize` is a string with its unit (`"2010494 B"`), which is how schema.org defines it, so a number under the same name was misleading. The new key has its own term, `dg:contentSizeBytes` (`xsd:integer`, vocabulary 0.7.0). Backfill `E` writes `contentSizeBytes`. No MoMa instance stored `contentSize` from v1.0.0: MoMa's mapping did not list it, and backfill `E` had not been run.

## v1.0.0 (30/11/2026)

### Changed: environment hosts come from configuration only

The service and its scripts no longer fall back to the dev hosts. `OIDC_ISSUER_URL` and `MOMA_API_URL` have no default: the deploy repos must set them on the API and Ray deployments, and the document endpoints answer 503 while they are missing. `scripts/backfill_profiles.py` reads MoMa from `MOMA_API_URL` and the token endpoint from `MOMA_TOKEN_URL` or `OIDC_ISSUER_URL`; `--env` only labels the run and gates prod writes.

### Added: running version in the health check

`GET /monitoring/health-check` reports `version`, the release tag the images were built from (`APP_VERSION` build argument, `dev` locally). The OpenAPI version is the same. Release notes now open with the tag's section of this changelog and list the issues closed in the milestone of the same name.

### Added: dataset size and file formats on the Dataset node

The MoMa profile's Dataset node (light and heavy) gains two keys, for the UI's dataset list:

- **`contentSize`**: the total size of the dataset's files in bytes, as a number. It is the sum of the `contentSize` of its `cr:FileObject`s, or `null` when no file has a size, as for a database-only dataset.
- **`encodingFormats`**: the distinct `encodingFormat` values of those files, sorted. It is `[]` when there are no files. Database tables add `text/sql`.

Files inside a FileSet are counted once, and a sheet of a workbook is not counted as a file. The vocabulary gains `dg:encodingFormats` (version 0.6.0), and the context maps it. `contentSize` keeps `sc:contentSize`. MoMa stores both keys only once its mapping lists them. Existing datasets get them from backfill `E` of `scripts/backfill_profiles.py` (`--only E`). That backfill reads only the stored graph, so it needs no Ray pod, LLM or S3. It never overwrites a stored value, and it rolls back like the others. Prod access through the backfill script now defaults to the `app` realm and also takes a password grant.

### Added: MathE document conversion operator

`POST /documents/convert4ap` is the document conversion operator of the MathE keywords Analytical Pattern, called by DMM. It reads the FileObject ids the `Document_Convert_Operator` takes as input, converts their PDFs to Markdown and fills the Markdown `ResultType` node of each file (`value`, `pages`, `model`, `fallbackPages`, `sha256`, or `error`). Every other part of the AP is returned unchanged. `POST /documents/convert` does the same without an AP. One request, one response: each file is converted in its own Ray task, and the request waits at most 240 s (`DOCUMENT_REQUEST_TIMEOUT_SECONDS`).

- **Quality mode** (default) transcribes every page with SCAYLE's `glm-5.3-flash` vision model, formulas as LaTeX; `fast` uses the CPU extraction below.
- **Files are found through MoMa with the caller's token**, so MoMa checks the caller's grant. Only PDFs are converted, and only from the dataset storage (`DATA_ROOT_PATH`), in the AP's dataset when it names one.
- **Conversions are cached** in Redis for 30 days by content hash, mode and model. Degraded and failed conversions are not.
- **Tokens are verified** against Keycloak (signature, issuer, audience `dataset-profiler-api`, role), behind their own switch, `DOCUMENTS_AUTH_ENABLED`, on by default. The `/profiler` endpoints' authentication is unchanged.

Keywords are not generated here: in-dataset-discovery ranks them against the Markdown. New settings: `MOMA_API_URL`, `DOCUMENT_MAX_FILES`, `DOCUMENT_REQUEST_TIMEOUT_SECONDS`, `DOCUMENT_CACHE_TTL_SECONDS`. See [MathE Document Endpoints](docs/docs/mathe-documents.md).

### Added: tests and release notes on every release

Pushing a `v*` tag now runs the test suite first (`.github/workflows/tests.yml`). The API and Ray images are built and pushed only if it passes. A GitHub Release is then created for the tag. Its notes list the commits and merged pull requests since the previous tag (`scripts/release_notes.sh`), and the JUnit test report is attached. The same tests run on pull requests and pushes to `main`.

The runners reach neither SCAYLE nor the dev VPN. Tests marked `live_llm` or `live_data_quality` are left out. So are tests marked `local_dataset`, which profile full datasets kept only under the git-ignored `tests/assets`. The ERA5-Land database tests skip themselves. Seven small fixtures the suite needs are now tracked.

### Changed: PDF text, OCR and document keywords in profiles

- **Scanned PDF pages are OCRed** with Tesseract (English by default, `DOCUMENT_OCR_LANGUAGE`). Their keywords, summary and CDD `raw_content` used to be empty. Handwriting is still beyond reach.
- **PDF text is read in reading order** with PyMuPDF4LLM, also across columns. Pages whose formulas the layout model drops keep their text layer. `raw_content` stays plain text.
- **Documents get at most 5 keywords** (was 8). This applies to PDF, text and JSON files.
- **Document keywords and summaries share a time budget per profiling job**, 10 minutes by default (`DOCUMENT_LLM_TIME_BUDGET_SECONDS`). Documents past it get empty keywords and summary.

New dependencies: `pymupdf4llm` (`>=1.28.2,<2`), `pymupdf` raised to `>=1.28.2,<2`, `pyjwt[crypto]`. The Ray image installs `tesseract-ocr` and `tesseract-ocr-eng`.

### Fixed: column statistics, types, samples and checksums

The structure of the profile is unchanged: the same keys, nesting, `@type`s and `@context`. Only values change. The rules are shared with croissant-laminate; see [Column Statistics](docs/docs/column-statistics.md).

- **Median and the 5th/95th percentiles are exact.** They were interpolated from the 10-bin histogram, which was far off on skewed data (a column of 990 × `1` and 10 × `1,000,000` reported a median of 50,011). Above 20 million numeric values per file they come from a t-digest.
- **Variance and standard deviation are exact** for columns whose mean is large compared with their spread. They used to come out as `0`.
- **`uniqueCount` is exact**, or `null` when a column has too many distinct values to count within the budget. It used to stop counting silently near 100,000, and could report up to 500,000.
- **Column types are decided from every value**, not from 3 random rows. `true`/`false` columns are `sc:Boolean` (they were `sc:Float`). Columns with a leading zero (`01234`) or a few non-numeric values are `sc:Text`, with null numeric statistics, as for any text column. Integer columns with missing values are `sc:Integer` (they were `sc:Float`).
- **Samples are deterministic and hold no missing values.** They are seeded from the file's content and the column's name. Leading-zero columns sample strings (`"01234"`).
- **`sha256` of a file is the hash of its content.** It was the hash of its path.
- **`includes` of a nested file set holds its whole path** (`a/b/*`, not `b/*`).
- **Excel sheet FileObjects carry the right sheet name.** A skipped empty or unreadable sheet used to shift the names of every later sheet.
- **Database samples of `jsonb` and array columns are JSON** (`{"k": 702}`). They were Python reprs (`{'k': 702}`).
- **Non-ASCII text in `examples`, `jsonTypes` and `topValues` is written as it is.** These properties are JSON strings inside the profile, and Greek came out as `\u039c` escapes, readable only after a second `json.loads`. They now hold `Μ`. The value is the same JSON once parsed.
- Malformed CSV rows (skipped or padded by pandas) are counted and logged with their line numbers.
- A warning is logged when a request's database host and port differ from the ones the profiler connects with. The profile still records the request's values.

New dependency: `fastdigest` (`>=0.14,<0.15`). Python 3.10 or later is required (the code already used 3.10 syntax).

### Existing profiles

Profiles created before this release have approximate (histogram-interpolated) medians and percentiles, possibly zero variance for large-valued columns, capped unique counts, `sc:Float` booleans and path-based checksums. They are not regenerated automatically. Editing a dataset re-profiles it with the fixed code. The structure of the profile is unchanged.
