# Security

This page summarizes the security-relevant aspects of the Dataset Profiler service.

## Authentication

The API supports optional token-based authentication, toggled with the
`ENABLE_AUTH` environment variable.

- When `ENABLE_AUTH=false` (the default), the endpoints are accessible without a token.
- When `ENABLE_AUTH=true`, every profiler endpoint requires a JWT supplied as a
  Bearer token in the `Authorization` header.

The service decodes the JWT **without verifying its signature** and only checks
that the `client_id` claim equals `airflow`. Requests with a missing or malformed
token are rejected with `401 Unauthorized`; valid tokens whose `client_id` is not
`airflow` are rejected with `403 Forbidden`.

See the [Configuration](configuration.md#authentication) section for the expected
token payload and more details.

!!! warning "Signature verification"

    The current implementation does not verify the JWT signature; it trusts the
    upstream gateway to do so. Authentication should therefore be relied upon only
    behind a trusted gateway that performs full token validation.

### Shadow check of the stricter rule (issue #47)

The profiler endpoints will move to the same verification as the document
endpoints: signature, issuer, audience and expiry, plus a privileged realm role
(`dg_admin`, `dg_system` or `dg_dataset-curator`). Before that is enforced, every
profiler request is also checked against the new rule, and the result is only
logged as `Profiler auth shadow check`. The log line carries the caller's
`azp`, `client_id`, `sub`, audience (`aud`) and realm roles. It also carries
`current_decision`, what today's check does, and `decision`, what the new rule
would do: `allow`, `deny_role`, `deny_token` (with `reason`, e.g.
`InvalidAudienceError`) or `unverifiable`. `would_change` marks the requests the
switch would affect. The answer is never changed, and the token is never logged.

The check runs whenever `OIDC_ISSUER_URL` is set, also with `ENABLE_AUTH=false`.
`PROFILER_AUTH_SHADOW=false` turns it off. After the realm's keys could not be
fetched, it pauses for 5 minutes.

```bash
kubectl -n athenarc logs deploy/dg-dataset-profiler-api --since=72h \
  | grep "Profiler auth shadow check"
```

### MathE document endpoints

The `/documents` endpoints verify tokens fully: RS256 signature against the
Keycloak realm's keys, issuer, audience, expiry and realm role. They have their
own switch, `DOCUMENTS_AUTH_ENABLED`, on by default and independent of
`ENABLE_AUTH`. They read files only through MoMa, with the caller's token, so
MoMa checks the caller's grant on the dataset. A file is read only from the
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
