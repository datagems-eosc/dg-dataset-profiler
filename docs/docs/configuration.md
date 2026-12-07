# Configuration

This document describes how to configure the Dataset Profiler service for different environments and use cases.

## Configuration Files

The Dataset Profiler service uses YAML configuration files located in the `dataset_profiler/configs/` directory:

- `config_dev.yml`: Development environment configuration
- `config_prod.yml`: Production environment configuration

The configuration file is selected via the `--config_file` command-line argument. When it is not provided, the service falls back to `config_prod.yml`. The production Docker image (`Dockerfile.api`) launches uvicorn pointing at `config_prod.yml`, while for local development you pass `--config_file dataset_profiler/configs/config_dev.yml`.

## Configuration Structure

The configuration files have the following structure:

```yaml
mode: "dev"  # or "prod"

fastapi:
  workers: 1
  debug: True
  reload: True
  host: '0.0.0.0'
  port: 4557

logging:
  level: "INFO"  # DEBUG, INFO, WARNING, ERROR, CRITICAL
  app_name: "dataset-profiler"
  enable_json_format: false
  file_log_path: "./dataset-profiler-dev.log"
```

Note that the production configuration file (`config_prod.yml`) does not have fastapi configuration since the deployed service has these parameters in the `uvicorn` command line found in `Dockerfile.api`:

```yaml
mode: "prod"

logging:
  level: "INFO"  # DEBUG, INFO, WARNING, ERROR, CRITICAL
  app_name: "dataset-profiler"
  enable_json_format: true
  file_log_path: "./logs/dataset-profiler-dev.log"
```

## Configuration Options

### FastAPI Configuration

| Option | Description | Default |
|--------|-------------|---------|
| host | Host to bind the API server | 0.0.0.0 |
| port | Port to bind the API server | 4557 |
| debug | Enable debug mode | True (dev) |
| workers | Number of worker processes | 1 |
| reload | Enable auto-reload on code changes | True (dev) |

### Logging Configuration

| Option | Description | Default |
|--------|-------------|---------|
| level | Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL) | INFO |
| app_name | Application name for logging | dataset-profiler |
| enable_json_format | Enable JSON formatted logs | false (dev), true (prod) |
| file_log_path | Path for log file | ./dataset-profiler-dev.log (dev), ./logs/dataset-profiler-dev.log (prod) |

## Environment Variables

Environment variables can be used to override configuration values. The following environment variables are supported based on the `.env.example` file:

| Variable | Description | Default (in code) |
|----------|-------------|---------|
| DATAGEMS_POSTGRES_HOST | PostgreSQL database host | (unset) |
| DATAGEMS_POSTGRES_PORT | PostgreSQL database port | (unset) |
| DATAGEMS_POSTGRES_USERNAME | PostgreSQL database username | (unset) |
| DATAGEMS_POSTGRES_PASSWORD | PostgreSQL database password | (unset) |
| DATAGEMS_TIMESCALE_DB_HOST | TimescaleDB database host | (unset) |
| DATAGEMS_TIMESCALE_DB_PORT | TimescaleDB database port | (unset) |
| DATAGEMS_TIMESCALE_DB_USERNAME | TimescaleDB database username | (unset) |
| DATAGEMS_TIMESCALE_DB_PASSWORD | TimescaleDB database password | (unset) |
| DATA_ROOT_PATH | Root path prepended to distribution file paths (mount to S3) | '' |
| MOUNT_POINT | Prefix prepended to `RawDataPath` connector dataset IDs when resolving raw data on the Ray worker | '' |
| S3_MOUNT | Where the bucket is mounted. The profile names a file under it by its `s3://` URL (`/s3/dataset/<id>/a.csv` is `s3://dataset/<id>/a.csv`); a file elsewhere keeps its path. `DOCUMENT_S3_MOUNT`, the earlier name, is still read | /s3 |
| CDD_PROFILE_PATH | Directory where generated CDD profile JSON files are written | '' |
| RAY_ADDRESS | Address of the Ray head node | ray://ray-head:10001 |
| REDIS_HOST | Redis host | redis |
| REDIS_PORT | Redis port | 6379 |
| REDIS_DB | Redis database number | 0 |
| BASE_URL | Root path prefix the API is served under (FastAPI `root_path`) | '' |
| ENABLE_AUTH | Require a verified Keycloak token with a privileged role on the `/profiler` endpoints (see [Authentication](#authentication)). Turn it off only for local runs | true |
| PROFILER_ALLOWED_ROLES | Comma-separated realm roles let in to the `/profiler` endpoints | dg_admin,dg_system,dg_dataset-curator |
| ENABLE_DATA_QUALITY | Enable LLM-based data quality error detection for tabular record sets (see [Data Quality](data-quality.md)) | false |
| ENABLE_DB_STATISTICS | Compute column statistics of database tables. Every row is read: tables up to 2M rows get exact statistics, larger ones one scan with percentiles from a block sample. Float fill values (\|x\| ≥ 1e30, e.g. -9e33) count as missing | false |
| DATA_QUALITY_LLM_PROVIDER | LLM provider for data quality detection (`scayle` or `bedrock`) | scayle |
| DATA_QUALITY_LLM_MODEL | Model override for data quality detection | qwen3.6 (scayle), us.anthropic.claude-sonnet-4-6 (bedrock) |
| DATA_QUALITY_LLM_TIMEOUT | LLM request timeout in seconds for data quality detection | 300 |
| CTA_LLM_MODEL | Model override for semantic type annotation (see [Semantic Types](semantic-types.md)) | qwen3 |
| ENABLE_DOCUMENT_LLM | Extract keywords and a summary for each PDF and text document and each JSON file, one SCAYLE call per file (see [Document Keywords & Summaries](document-descriptions.md)) | true |
| DOCUMENT_LLM_MODEL | Model override for document keywords and summaries | qwen3.8-flash-next |
| DOCUMENT_LLM_TIMEOUT | LLM request timeout in seconds for document keywords and summaries | 120 |
| DOCUMENT_LLM_TIME_BUDGET_SECONDS | LLM time all documents of one profiling job may use; later documents get no keywords or summary. 0 or less for no limit | 600 |
| DOCUMENT_OCR_ENABLED | OCR PDF pages without a text layer with Tesseract | true |
| DOCUMENT_OCR_LANGUAGE | Tesseract languages, e.g. `eng+deu+fra`; each needs its `tesseract-ocr-<lang>` package | eng |
| DOCUMENTS_AUTH_ENABLED and the other `/documents` settings | See [MathE Document Endpoints](mathe-documents.md#configuration) | |
| ENABLE_JSON_RECORD_SETS | Include JSON record sets in the MoMa profile; the CDD profile always has them (see [JSON Profiling](json-profiling.md)) | true |
| JSON_LLM_MAX_FILES_PER_FOLDER | JSON files per folder that get semantic types and a summary; the rest are profiled without them | 20 |
| SCAYLE_BASE_URL | SCAYLE LLM service base URL (ends in `/api`) | (unset) |
| SCAYLE_USERNAME | SCAYLE LLM service username | (unset) |
| SCAYLE_PASSWORD | SCAYLE LLM service password | (unset) |
| SCAYLE_VERIFY_SSL | Verify the SCAYLE TLS certificate | true |

!!! note

    The defaults above are the fallbacks hard-coded in the application. The
    `.env.example` file ships example values that may differ (e.g. it uses
    `localhost`-based hosts suitable for running the dependencies locally).

## Authentication

With `ENABLE_AUTH` on (the default), every `/profiler` request must carry a Keycloak access token:

```
Authorization: Bearer <token>
```

The token is verified against the realm in `OIDC_ISSUER_URL` (signature, issuer, expiry), must carry the audience `OIDC_AUDIENCE` (`dataset-profiler` in the deploy repos) and one of the realm roles in `PROFILER_ALLOWED_ROLES` (`dg_admin`, `dg_system`, `dg_dataset-curator`). The claims that matter, from the Airflow client's token on dev:

```json
{
  "iss": "https://datagems-dev.scayle.es/oauth/realms/dev",
  "aud": ["dataset-profiler", "..."],
  "azp": "airflow",
  "realm_access": {"roles": ["default-roles-dev", "dg_system", "offline_access", "uma_authorization"]},
  "scope": "datagems"
}
```

See [Security](security.md#authentication) for the error codes. With `ENABLE_AUTH=false`, for local runs only, the endpoints accept any request, with or without a token.
