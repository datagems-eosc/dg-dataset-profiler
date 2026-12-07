"""Authentication of the /profiler endpoints (issue #47): verified token + privileged role."""

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from dataset_profiler.errors import install_error_handling
from dataset_profiler.routes import auth, document_auth

ISSUER = "https://keycloak.test/oauth/realms/dev"
AUDIENCE = "dataset-profiler"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
# What the check up to v1.0.4 accepted: any payload with client_id airflow, unsigned.
FORGED = jwt.encode({"client_id": "airflow", "sub": "x"}, "not-the-key", algorithm="HS256")


def token(roles=("dg_system",), audience=(AUDIENCE, "account"), issuer=ISSUER, key=KEY,
          expires_in=300, client_id="airflow"):
    claims = {"iss": issuer, "aud": list(audience), "sub": "svc-account", "azp": client_id,
              "client_id": client_id, "exp": int(time.time()) + expires_in,
              "realm_access": {"roles": list(roles)}}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


@pytest.fixture(autouse=True)
def realm(monkeypatch):
    monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
    monkeypatch.setenv("OIDC_AUDIENCE", AUDIENCE)
    monkeypatch.delenv("ENABLE_AUTH", raising=False)
    monkeypatch.delenv("PROFILER_ALLOWED_ROLES", raising=False)
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda t: SimpleNamespace(key=KEY.public_key()))
    monkeypatch.setattr(document_auth, "_jwks_client", lambda issuer, verify_ssl: keys)


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/profiler/job_status/{job_id}")
    def job_status(job_id: str, claims=Depends(auth.validate_token)):
        return {"azp": claims["azp"] if claims else None}

    install_error_handling(app)
    return TestClient(app)


def call(client, bearer=None):
    headers = {"Authorization": f"Bearer {bearer}"} if bearer is not None else {}
    return client.get("/profiler/job_status/j1", headers=headers)


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code and body["source"] == "dg-dataset-profiler"
    return body


def test_auth_is_on_by_default():
    assert auth.is_auth_enabled() is True


@pytest.mark.parametrize("role", ["dg_system", "dg_admin", "dg_dataset-curator"])
def test_a_privileged_role_is_let_in(client, role):
    response = call(client, token(roles=("default-roles-dev", role)))
    assert response.status_code == 200
    assert response.json() == {"azp": "airflow"}


def test_the_client_name_no_longer_matters(client):
    """Before, only client_id "airflow" passed; now the role decides."""
    assert call(client, token(client_id="another-service")).status_code == 200


def test_a_user_without_a_privileged_role_is_refused(client):
    body = assert_error(call(client, token(roles=("dg_user", "user"))), 403, "AUTH_ROLE_REQUIRED")
    assert body["context"]["roles"] == ["dg_admin", "dg_dataset-curator", "dg_system"]


def test_a_forged_airflow_token_is_refused(client):
    assert_error(call(client, FORGED), 401, "AUTH_TOKEN_INVALID")


@pytest.mark.parametrize("kwargs", [
    {"audience": ("account",)},
    {"issuer": "https://elsewhere/realms/x"},
    {"expires_in": -60},
    {"key": OTHER_KEY},
], ids=["audience", "issuer", "expired", "signature"])
def test_an_invalid_token_is_refused(client, kwargs):
    response = call(client, token(**kwargs))
    assert_error(response, 401, "AUTH_TOKEN_INVALID")
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_missing_token_is_401(client):
    response = call(client)
    assert_error(response, 401, "AUTH_TOKEN_MISSING")
    assert response.headers["www-authenticate"] == "Bearer"


def test_unreachable_keys_are_503(client, monkeypatch):
    def unreachable(issuer, verify_ssl):
        raise jwt.PyJWKClientConnectionError("connection refused")

    monkeypatch.setattr(document_auth, "_jwks_client", unreachable)
    assert_error(call(client, token()), 503, "AUTH_UNAVAILABLE")


def test_without_an_issuer_it_is_not_configured(client, monkeypatch):
    monkeypatch.delenv("OIDC_ISSUER_URL")
    assert_error(call(client, token()), 503, "SERVICE_NOT_CONFIGURED")


def test_the_roles_can_be_configured(client, monkeypatch):
    monkeypatch.setenv("PROFILER_ALLOWED_ROLES", "dg_admin")
    assert_error(call(client, token(roles=("dg_system",))), 403, "AUTH_ROLE_REQUIRED")
    assert call(client, token(roles=("dg_admin",))).status_code == 200


@pytest.mark.parametrize("bearer", [None, "anything"])
def test_auth_off_lets_everything_in(client, monkeypatch, bearer):
    monkeypatch.setenv("ENABLE_AUTH", "false")
    assert call(client, bearer).status_code == 200


def test_every_profiler_endpoint_is_guarded():
    from dataset_profiler.routes.profiler import router

    for route in router.routes:
        dependencies = {d.call for d in route.dependant.dependencies}
        assert auth.validate_token in dependencies, route.path
