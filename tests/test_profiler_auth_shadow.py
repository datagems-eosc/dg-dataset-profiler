"""The /profiler auth shadow check (issue #47): logs the enforced rule's decision, changes nothing."""

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from dataset_profiler.routes import auth, document_auth

ISSUER = "https://keycloak.test/oauth/realms/dev"
AUDIENCE = "dataset-profiler"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
# The kind of token today's check accepts: unsigned payload, client_id airflow.
FORGED = jwt.encode({"client_id": "airflow", "sub": "x"}, "not-the-key", algorithm="HS256")


def token(roles=("dg_system",), audience=(AUDIENCE, "account"), issuer=ISSUER, key=KEY,
          expires_in=300, client_id="airflow"):
    claims = {"iss": issuer, "aud": list(audience), "sub": "svc-account", "azp": client_id,
              "client_id": client_id, "exp": int(time.time()) + expires_in,
              "realm_access": {"roles": list(roles)}}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


class Recorder:
    def __init__(self):
        self.lines = []

    def info(self, event, **fields):
        self.lines.append(("info", event, fields))

    def warning(self, event, **fields):
        self.lines.append(("warning", event, fields))

    error = warning

    def shadow(self):
        found = [f for level, e, f in self.lines if e == "Profiler auth shadow check"]
        assert len(found) == 1, self.lines
        return found[0]


@pytest.fixture
def log(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(auth, "logger", recorder)
    monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
    monkeypatch.setenv("OIDC_AUDIENCE", AUDIENCE)
    monkeypatch.delenv("PROFILER_AUTH_SHADOW", raising=False)
    monkeypatch.setattr(auth, "_shadow_paused_until", 0.0)
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda t: SimpleNamespace(key=KEY.public_key()))
    monkeypatch.setattr(document_auth, "_jwks_client", lambda issuer, verify_ssl: keys)
    return recorder


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/profiler/job_status/{job_id}")
    def job_status(job_id: str, token=Depends(auth.validate_token)):
        return {"token": token}

    return TestClient(app)


def call(client, bearer):
    return client.get("/profiler/job_status/j1", headers={"Authorization": f"Bearer {bearer}"})


def test_a_system_client_would_be_allowed(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", True)
    assert call(client, token()).status_code == 200
    line = log.shadow()
    assert line["decision"] == "allow" and line["would_allow"] is True
    assert line["matched_roles"] == ["dg_system"] and line["azp"] == "airflow"
    assert line["current_decision"] == "allow" and line["would_change"] is False
    assert line["path"] == "/profiler/job_status/j1"


def test_a_user_without_a_privileged_role_would_be_refused(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", False)
    assert call(client, token(roles=("dg_user",), client_id="swagger-client")).status_code == 200
    line = log.shadow()
    assert (line["decision"], line["current_decision"], line["would_change"]) == (
        "deny_role", "allow_auth_off", True)
    assert line["roles"] == ["dg_user"]


def test_a_forged_token_is_still_accepted_but_logged(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", True)
    response = call(client, FORGED)
    assert response.status_code == 200          # today's behaviour, unchanged
    line = log.shadow()
    assert line["decision"] == "deny_token" and line["would_change"] is True
    assert line["client_id"] == "airflow"


@pytest.mark.parametrize("kwargs, reason", [
    ({"audience": ("account",)}, "InvalidAudienceError"),
    ({"issuer": "https://elsewhere/realms/x"}, "InvalidIssuerError"),
    ({"expires_in": -60}, "ExpiredSignatureError"),
    ({"key": OTHER_KEY}, "InvalidSignatureError"),
])
def test_the_failed_check_is_named(client, log, monkeypatch, kwargs, reason):
    monkeypatch.setattr(auth, "ENABLE_AUTH", False)
    call(client, token(**kwargs))
    line = log.shadow()
    assert line["decision"] == "deny_token" and line["reason"] == reason
    if "audience" in kwargs:
        assert line["aud"] == ["account"]   # the audience the token carried, to fix the client


def test_the_token_itself_is_never_logged(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", True)
    bearer = token()
    call(client, bearer)
    assert bearer not in repr(log.lines)
    assert bearer.split(".")[2] not in repr(log.lines)


def test_unavailable_keys_pause_the_check(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", True)
    calls = []

    def unreachable(issuer, verify_ssl):
        calls.append(1)
        raise jwt.PyJWKClientConnectionError("connection refused")

    monkeypatch.setattr(document_auth, "_jwks_client", unreachable)
    monkeypatch.setattr(document_auth, "logger", Recorder())
    assert call(client, token()).status_code == 200
    assert call(client, token()).status_code == 200
    assert log.shadow()["decision"] == "unverifiable"
    assert len(calls) == 1                       # the second request skipped the check


def test_today_s_rule_still_decides(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", True)
    response = call(client, token(roles=("dg_system",), client_id="other-client"))
    assert response.status_code == 403          # verified and privileged, but not "airflow"
    assert log.shadow()["would_change"] is True


@pytest.mark.parametrize("env", [{"PROFILER_AUTH_SHADOW": "false"}, {"OIDC_ISSUER_URL": ""}])
def test_the_check_can_be_off(client, log, monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(auth, "ENABLE_AUTH", False)
    assert call(client, token()).status_code == 200
    assert not [e for _, e, _ in log.lines if e == "Profiler auth shadow check"]


def test_a_crash_in_the_check_never_fails_the_request(client, log, monkeypatch):
    monkeypatch.setattr(auth, "ENABLE_AUTH", False)
    monkeypatch.setattr(auth, "shadow_decision", lambda t: 1 / 0)
    assert call(client, token()).status_code == 200
    assert ("warning", "Profiler auth shadow check failed",
            {"error_type": "ZeroDivisionError"}) in log.lines
