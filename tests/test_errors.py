"""The DataGEMS common error format: handlers, correlation ids, documented codes."""

import re
from pathlib import Path

import pytest
import structlog
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from dataset_profiler.errors import CODES, ServiceError, install_error_handling, upstream_causes

DOCS = Path(__file__).resolve().parents[1] / "docs" / "docs" / "error-codes.md"


class Body(BaseModel):
    count: int


@pytest.fixture
def client():
    app = FastAPI()
    install_error_handling(app)
    seen = {}

    @app.post("/items")
    def items(body: Body):
        return {"count": body.count}

    @app.get("/crash")
    def crash():
        raise RuntimeError("password=hunter2 at postgresql://10.0.0.5:5432/db")

    @app.get("/plain")
    def plain():
        raise HTTPException(status_code=401, detail="Invalid authentication token")

    @app.get("/coded")
    def coded():
        raise ServiceError("PROFILE_NOT_FOUND", "No profile", context={"profileJobId": "j1"})

    @app.get("/logged")
    def logged():
        seen.update(structlog.contextvars.get_contextvars())
        return {}

    test_client = TestClient(app, raise_server_exceptions=False)
    test_client.seen = seen
    return test_client


def test_unknown_route(client):
    response = client.get("/nope")
    body = response.json()
    assert response.status_code == 404
    assert (body["source"], body["code"], body["visibility"]) == (
        "dg-dataset-profiler", "ROUTE_NOT_FOUND", "system")
    assert body["detail"] == "Not Found"


def test_method_not_allowed(client):
    assert client.get("/items").json()["code"] == "METHOD_NOT_ALLOWED"


def test_validation_error(client):
    body = client.post("/items", json={"count": "many"}).json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["context"]["errors"][0]["field"] == "count"


def test_unhandled_error_hides_its_text(client):
    response = client.get("/crash")
    body = response.json()
    assert response.status_code == 500
    assert (body["code"], body["visibility"]) == ("INTERNAL_ERROR", "system")
    assert "hunter2" not in response.text and "10.0.0.5" not in response.text
    assert body["correlationId"] == response.headers["x-tracking-correlation"]


def test_a_plain_http_exception_gets_a_code(client):
    body = client.get("/plain").json()
    assert (body["code"], body["message"], body["detail"]) == (
        "UNAUTHENTICATED", "Invalid authentication token", "Invalid authentication token")


def test_a_service_error_keeps_its_code_and_context(client):
    response = client.get("/coded")
    body = response.json()
    assert response.status_code == 404
    assert body["code"] == "PROFILE_NOT_FOUND" and body["context"] == {"profileJobId": "j1"}
    assert body["causes"] == []


def test_the_callers_correlation_id_is_kept_and_logged(client):
    response = client.get("/logged", headers={"x-tracking-correlation": "abc-123"})
    assert response.headers["x-tracking-correlation"] == "abc-123"
    assert client.seen["correlation_id"] == "abc-123"
    assert "correlation_id" not in structlog.contextvars.get_contextvars()


def test_a_malformed_correlation_id_is_replaced(client):
    response = client.get("/coded", headers={"x-tracking-correlation": "bad id\nwith newline"})
    cid = response.json()["correlationId"]
    assert re.fullmatch(r"[0-9a-f]{32}", cid) and response.headers["x-tracking-correlation"] == cid


def test_service_error_works_without_the_handlers():
    app = FastAPI()

    @app.get("/coded")
    def coded():
        raise ServiceError("RAY_UNAVAILABLE", "Ray down")

    response = TestClient(app).get("/coded")
    assert response.status_code == 503 and response.json() == {"detail": "Ray down"}


def test_upstream_causes_flatten_the_chain():
    inner = {"source": "c", "code": "X", "visibility": "user", "message": "m"}
    body = {"source": "b", "code": 7, "visibility": "system", "message": "n", "causes": [inner, "junk"]}
    assert upstream_causes(424, body, "b") == [
        {"statusCode": 424, "source": "b", "code": 7, "visibility": "system", "message": "n"}, inner]
    assert upstream_causes(500, {"error": "oops"}, "b")[0]["code"] == "UPSTREAM_ERROR"


def test_every_code_is_documented():
    documented = set(re.findall(r"^\| `([A-Z_]+)` \|", DOCS.read_text(), flags=re.M))
    assert documented == set(CODES)


def test_codes_are_well_formed():
    for spec in CODES.values():
        assert re.fullmatch(r"[A-Z][A-Z_]+", spec.code)
        assert spec.visibility in ("user", "system")
        assert 400 <= spec.status <= 599
