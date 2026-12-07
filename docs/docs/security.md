# Security

This page summarizes the security-relevant aspects of the Dataset Profiler service.

## Authentication

The `/profiler` endpoints require a Keycloak access token in the
`Authorization: Bearer <token>` header (issue #47). The token is verified as for
the document endpoints:

1. its RS256 signature against the realm's keys, found through
   `{OIDC_ISSUER_URL}/.well-known/openid-configuration`;
2. the issuer `OIDC_ISSUER_URL`, the audience `OIDC_AUDIENCE` and an unexpired token;
3. one of the realm roles in `PROFILER_ALLOWED_ROLES`, by default `dg_admin`,
   `dg_system` or `dg_dataset-curator`.

The caller is dg-data-workflow's Airflow client. It gets a `client_credentials`
token with scope `datagems`, which adds the `dataset-profiler` audience, and its
service account holds `dg_system`.

| Status | Code | When |
|---|---|---|
| `401` | `AUTH_TOKEN_MISSING` | No bearer token |
| `401` | `AUTH_TOKEN_INVALID` | Malformed, wrongly signed or expired token; wrong issuer or audience |
| `403` | `AUTH_ROLE_REQUIRED` | Valid token without one of the allowed roles |
| `503` | `AUTH_UNAVAILABLE` | The realm's keys cannot be fetched |
| `503` | `SERVICE_NOT_CONFIGURED` | `OIDC_ISSUER_URL` is not set |

`ENABLE_AUTH` is on by default. `ENABLE_AUTH=false` turns the check off, for
local runs and tests only: every request is then let in, with or without a
token. Up to v1.0.4 the token was decoded without verifying its signature and
only had to carry `client_id: airflow`.

### MathE document endpoints

The `/documents` endpoints verify tokens fully: RS256 signature against the
Keycloak realm's keys, issuer, audience, expiry and realm role. They have their
own switch, `DOCUMENTS_AUTH_ENABLED`, on by default and independent of
`ENABLE_AUTH`, and they let in more roles (`DOCUMENTS_ALLOWED_ROLES`). They read files only through MoMa, with the caller's token, so
MoMa checks that the caller may browse the dataset. Reading the content needs
more: `dg_ds-download` for `/documents/convert`, which returns the Markdown, and
`dg_ds-search` for `/documents/convert4ap`, whose Markdown only feeds keyword
matching. The grants are read from the Gateway with the caller's token; callers
with `dg_admin`, `dg_system` or `dg_dataset-curator` are not checked. A file is read only from the
dataset storage (`DATA_ROOT_PATH`), symlinks resolved, and only when it is a
PDF; a `contentUrl` sent in the request is ignored. See
[MathE Document Endpoints](mathe-documents.md#authentication).

## Transport

The service is intended to be deployed behind the DataGEMS platform gateway, which
terminates TLS and handles external exposure. See [Deployment](deployment.md).

## Secrets & Configuration

Credentials (database, Redis, SCAYLE, etc.) are provided through environment
variables and must not be committed to the repository. See
[Configuration](configuration.md#environment-variables) for the full list.
