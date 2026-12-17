"""MathE document endpoints: auth, grants, FileObject lookup, the AP, the cache, Ray and timeouts.

Tokens are real RS256 JWTs signed with a key generated here. The identity
provider's keys, MoMa, the Gateway's grant lookup, Redis and Ray are faked; the files are real, under a
temporary "/s3" mount.
"""

import asyncio
import copy
import shutil
import threading
import time
from types import SimpleNamespace

import httpx
import jwt
import pymupdf
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dataset_profiler.document_processing import dataset_grants, file_objects, markdown_cache
from dataset_profiler.document_processing.service import ConversionMode, ConvertResult
from dataset_profiler.document_processing.vlm_transcription import TranscriptionError
from dataset_profiler.errors import install_error_handling
from dataset_profiler.job_manager import document_job
from dataset_profiler.routes import document_auth, documents

ISSUER = "https://keycloak.test/oauth/realms/dev"
AUDIENCE = "dataset-profiler-api"
PDF = "tests/assets/dummy_data/data/pdfs/960.pdf"   # 3 pages
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

DATASET = "0c9b7e65-2f3a-4d18-b6e4-9a1c5d7e8f12"
OTHER_DATASET = "9d0c1b2a-3e4f-4a5b-8c6d-7e8f9a0b1c2d"
AP_ID = "6f1c2a4e-0b7d-4c1e-9a52-3d1f0e8b7a10"
OPERATOR = "a3e5d9c2-71f4-4b8e-8c0a-5e2b9d4f6c11"
KEYWORDS_OPERATOR = "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e"
FILE_A = "5b2d8f17-9c4e-4a63-8d1b-7e0f2a6c9d13"
FILE_B = "7c3e9a28-0d5f-4b74-9e2c-8f1a3b7d0e24"
GATEWAY = "https://gateway.test/gw"
ALL_GRANTS = {"dg_ds-browse", "dg_ds-search", "dg_ds-download"}


def make_token(roles=("dg_user",), audience=AUDIENCE, issuer=ISSUER, key=SIGNING_KEY,
               expires_in=300):
    claims = {
        "iss": issuer, "aud": audience, "sub": "mathe-backend", "azp": "dg-app-api",
        "exp": int(time.time()) + expires_in, "realm_access": {"roles": list(roles)},
    }
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


def auth(token=None):
    return {"Authorization": f"Bearer {token or make_token()}"}


# --- fakes -------------------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.values, self.ttls = {}, {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self.values[key], self.ttls[key] = value, ex


class FakeMoMa:
    """MoMa's GET /api/nodes/{id}: nodes by id, and the requests it got."""

    def __init__(self):
        self.nodes, self.calls, self.down = {}, [], False
        self.answer = None    # (status, body) for every request, instead of the nodes

    def add_pdf(self, node_id, content_url, encoding="application/pdf", **properties):
        self.nodes[node_id] = {"id": node_id, "labels": ["cr:FileObject"], "properties": {
            "contentUrl": content_url, "encodingFormat": encoding, "name": "x.pdf", **properties}}

    def get(self, url, headers, timeout):
        self.calls.append((url, headers))
        if self.down:
            raise requests.ConnectionError("connection refused")
        if self.answer is not None:
            status, body = self.answer

            def body_json():
                if isinstance(body, str):
                    raise ValueError("not JSON")
                return body
            return SimpleNamespace(status_code=status, ok=status < 400, json=body_json,
                                   text=body if isinstance(body, str) else "")
        node = self.nodes.get(url.rsplit("/", 1)[-1])
        return SimpleNamespace(status_code=200 if node else 404, ok=node is not None,
                               json=lambda: node, text="")


class FakeGateway:
    """The Gateway's GET /api/principal/me/context-grants/dataset: the caller's roles per dataset."""

    def __init__(self):
        self.grants = {DATASET: set(ALL_GRANTS), OTHER_DATASET: set(ALL_GRANTS)}
        self.calls, self.down, self.answer = [], False, None

    def get(self, url, headers, timeout, params):
        self.calls.append((url, headers, [value for _, value in params]))
        if self.down:
            raise requests.ConnectionError("connection refused")
        status, body = self.answer or (200, {d: sorted(self.grants[d])
                                             for _, d in params if d in self.grants})
        return SimpleNamespace(status_code=status, ok=status < 400, json=lambda: body, text="")


class FakeRay:
    """Runs each task in-process when it is submitted; records the submissions."""

    def __init__(self):
        self.submitted, self.finish, self.cancelled = [], True, False
        self.wait_hook = None

    def remote(self, *args):
        self.submitted.append(args)
        return document_job.convert_and_cache(*args)

    def wait(self, refs, num_returns, timeout):
        if self.wait_hook:
            self.wait_hook()
        return (refs, []) if self.finish else ([], refs)

    def get(self, ref):
        return ref

    def cancel(self, ref):
        self.cancelled = True


@pytest.fixture
def storage(tmp_path, monkeypatch):
    """A "/s3" mount holding dataset DATASET with two PDFs, and another dataset."""
    mount = tmp_path / "s3"
    folder = mount / "dataset" / DATASET
    folder.mkdir(parents=True)
    shutil.copy(PDF, folder / "129.pdf")
    other = pymupdf.open()       # different content from 129.pdf
    other.new_page().insert_text((72, 72), "Integration by parts")
    other.save(folder / "130.pdf")
    (folder / "broken.pdf").write_bytes(b"not a pdf at all")
    (mount / "dataset" / OTHER_DATASET).mkdir()
    shutil.copy(PDF, mount / "dataset" / OTHER_DATASET / "secret.pdf")
    monkeypatch.setenv("DOCUMENT_S3_MOUNT", str(mount))
    monkeypatch.setenv("DATA_ROOT_PATH", str(mount / "dataset") + "/")
    return mount


@pytest.fixture
def moma(monkeypatch, storage):
    fake = FakeMoMa()
    fake.add_pdf(FILE_A, f"s3://dataset/{DATASET}/129.pdf", sha256="stale-profile-hash")
    fake.add_pdf(FILE_B, f"/s3/dataset/{DATASET}/130.pdf")
    monkeypatch.setattr(file_objects.requests, "get", fake.get)
    monkeypatch.setenv("MOMA_API_URL", "https://moma.test/moma2/v1/")
    return fake


@pytest.fixture
def gateway(monkeypatch, moma):
    """Both services answer through requests.get: calls to the Gateway go to the fake Gateway."""
    fake = FakeGateway()

    def route(url, headers, timeout, params=None):
        if url.startswith(GATEWAY):
            return fake.get(url, headers, timeout, params)
        return moma.get(url, headers=headers, timeout=timeout)

    monkeypatch.setattr(dataset_grants.requests, "get", route)
    monkeypatch.setenv("GATEWAY_API_URL", GATEWAY + "/")
    for name in ("DOCUMENTS_CONVERT_GRANT", "DOCUMENTS_CONVERT4AP_GRANT"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(markdown_cache, "get_redis_client", lambda: fake)
    return fake


@pytest.fixture
def converted(monkeypatch):
    """convert_document, faked: the file's name as Markdown; records the paths."""
    paths = []

    def fake_convert(path, mode):
        paths.append(path)
        return ConvertResult(markdown=f"# {path.rsplit('/', 1)[-1]} Μαθηματικά", pages=3,
                             mode=mode, model="glm-5.3-flash" if mode == "quality" else "")

    monkeypatch.setattr(document_job, "convert_document", fake_convert)
    return paths


@pytest.fixture
def ray(monkeypatch):
    fake = FakeRay()
    monkeypatch.setattr(documents.ray_client, "ensure_connection", lambda: True)
    monkeypatch.setattr(documents, "convert_document_task", fake)
    monkeypatch.setattr(documents, "ray", fake)
    return fake


@pytest.fixture
def app(monkeypatch, moma, gateway, redis, converted, ray):
    monkeypatch.setenv("DOCUMENTS_AUTH_ENABLED", "true")
    monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
    monkeypatch.setenv("OIDC_AUDIENCE", AUDIENCE)
    for name in ("DOCUMENTS_ALLOWED_ROLES", "DOCUMENT_MAX_FILES", "DOCUMENT_MAX_PAGES",
                 "DOCUMENT_REQUEST_TIMEOUT_SECONDS", "DOCUMENT_VLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(
        key=SIGNING_KEY.public_key()))
    monkeypatch.setattr(document_auth, "_jwks_client", lambda issuer, verify_ssl: keys)
    application = FastAPI()
    install_error_handling(application)
    application.include_router(documents.router)
    return application


@pytest.fixture
def client(app):
    return TestClient(app)


MARKDOWN_NODE = "00000000-0000-4000-8000-000000000001"
KEYWORDS_NODE = "00000000-0000-4000-9000-000000000001"


def make_ap(files=(FILE_A,), mode="quality", dataset=DATASET, file_properties=None, state=None):
    """An AP as the AP Generator builds it: convert, then keyword matching, wired through one
    Markdown ResultType. The files are FileObject nodes linked by input, unless state is given."""
    nodes = [
        {"id": AP_ID, "labels": ["Analytical_Pattern"], "properties": {"name": "Document keywords"}},
        {"id": OPERATOR, "labels": ["Document_Convert_Operator", "Operator"],
         "properties": {"name": "Convert", "mode": mode, "startTime": "2026-11-26T10:00:00Z",
                        "outputs": [{"name": "markdown", "type": "array"}]}},
        {"id": KEYWORDS_OPERATOR, "labels": ["Keyword_Matching_Operator", "Operator"],
         "properties": {"method": "hybrid"}},
        {"id": MARKDOWN_NODE, "labels": ["ResultType", "array"], "properties": {"name": "markdown"}},
        {"id": KEYWORDS_NODE, "labels": ["ResultType", "array"], "properties": {"name": "keywords"}},
    ]
    edges = [
        {"from": AP_ID, "to": OPERATOR, "labels": ["consist_of"]},
        {"from": AP_ID, "to": KEYWORDS_OPERATOR, "labels": ["consist_of"]},
        {"from": KEYWORDS_OPERATOR, "to": OPERATOR, "labels": ["follows"]},
        {"from": OPERATOR, "to": MARKDOWN_NODE, "labels": ["output"],
         "properties": {"mapping": {"to['markdown']": "from['outputs']['markdown']"}}},
        {"from": MARKDOWN_NODE, "to": KEYWORDS_OPERATOR, "labels": ["input"],
         "properties": {"mapping": {"to['inputs']['markdown']": "from['markdown']"}}},
        {"from": KEYWORDS_OPERATOR, "to": KEYWORDS_NODE, "labels": ["output"]},
    ]
    payload = {"ap": {"nodes": nodes, "edges": edges},
               "state": {KEYWORDS_OPERATOR: {"inputs": {"candidates": ["integral", "λ"], "k": 10}}}}
    if state is not None:
        payload["state"][OPERATOR] = {"inputs": state}
        return payload
    if dataset:
        nodes.append({"id": dataset, "labels": ["sc:Dataset"]})
    for file_id in files:
        nodes.append({"id": file_id, "labels": ["cr:FileObject"],
                      "properties": dict(file_properties or {})})
        edges.append({"from": OPERATOR, "to": file_id, "labels": ["input"]})
        if dataset:
            edges.append({"from": dataset, "to": file_id, "labels": ["distribution"]})
    return payload


def markdown_node(ap):
    return next(n for n in ap["ap"]["nodes"] if n["id"] == MARKDOWN_NODE)


def entries(ap):
    """The Markdown node's entries, by FileObject id."""
    return {e["fileObjectId"]: e for e in markdown_node(ap)["properties"]["value"]}


def post_ap(client, ap, **kwargs):
    return client.post("/documents/convert4ap", json=ap, headers=kwargs.pop("headers", auth()),
                       **kwargs)


# --- the AP round trip -----------------------------------------------------------------

def test_the_markdown_node_is_filled_and_the_rest_is_unchanged(client):
    sent = make_ap(files=(FILE_A, FILE_B))
    response = post_ap(client, sent)
    assert response.status_code == 200
    returned = response.json()

    value = markdown_node(returned)["properties"]["value"]
    assert [e["fileObjectId"] for e in value] == [FILE_A, FILE_B]      # request order
    for entry, name in zip(value, ("129.pdf", "130.pdf")):
        assert entry["markdown"] == f"# {name} Μαθηματικά"
        assert entry["pages"] == 3
        assert entry["model"] == "glm-5.3-flash"
        assert entry["fallbackPages"] == []
        assert len(entry["sha256"]) == 64
        assert "error" not in entry

    # Everything but the Markdown node's value, state included, is returned exactly as sent.
    expected = copy.deepcopy(sent)
    markdown_node(expected)["properties"]["value"] = value
    assert returned == expected
    # Greek is sent as UTF-8, not as \u escapes.
    assert "Μαθηματικά".encode() in response.content


def test_mode_is_read_from_the_operator(client, ray):
    assert post_ap(client, make_ap(mode="fast")).status_code == 200
    assert ray.submitted[0][1] == "fast"
    assert post_ap(client, make_ap()).status_code == 200
    assert ray.submitted[1][1] == "quality"


def test_the_inputs_are_read_from_state_first(client, ray, converted):
    # As the AP Generator's /plan returns them: no FileObject or Dataset node in the AP.
    sent = make_ap(state={"fileObjectIds": [FILE_B, FILE_A, FILE_B], "datasetId": DATASET,
                          "mode": "fast"})
    response = post_ap(client, sent)
    assert response.status_code == 200
    returned = response.json()
    assert [e["fileObjectId"] for e in markdown_node(returned)["properties"]["value"]] == [FILE_B, FILE_A]
    assert {s[1] for s in ray.submitted} == {"fast"}
    assert returned["state"] == sent["state"]


def test_the_dataset_in_state_restricts_the_files(client, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{OTHER_DATASET}/secret.pdf")
    response = post_ap(client, make_ap(state={"fileObjectIds": [FILE_A], "datasetId": DATASET}))
    assert response.status_code == 400
    assert response.json()["code"] == "FILE_NOT_IN_DATASET"


def test_file_object_nodes_may_point_to_the_operator(client):
    # The AP Generator's own direction for inputs: the input node --input--> the operator.
    ap = make_ap()
    for edge in ap["ap"]["edges"]:
        if edge["from"] == OPERATOR and edge["to"] == FILE_A:
            edge["from"], edge["to"] = FILE_A, OPERATOR
    response = post_ap(client, ap)
    assert response.status_code == 200
    assert list(entries(response.json())) == [FILE_A]


def test_an_unnamed_output_node_is_filled(client):
    ap = make_ap()
    del markdown_node(ap)["properties"]["name"]
    returned = post_ap(client, ap).json()
    assert markdown_node(returned)["properties"]["name"] == "markdown"
    assert list(entries(returned)) == [FILE_A]


def test_a_failed_file_is_reported_on_its_node_only(client, monkeypatch, converted):
    real = document_job.convert_document

    def fail_on_130(path, mode):
        if path.endswith("130.pdf"):
            raise TranscriptionError("The vision model could not transcribe any page")
        return real(path, mode)

    monkeypatch.setattr(document_job, "convert_document", fail_on_130)
    returned = post_ap(client, make_ap(files=(FILE_A, FILE_B))).json()
    assert entries(returned)[FILE_A]["markdown"].startswith("# 129.pdf")
    failed = entries(returned)[FILE_B]
    assert failed["error"] == "The vision model could not transcribe any page"
    assert "markdown" not in failed and len(failed["sha256"]) == 64


def test_internal_errors_are_not_leaked(client, monkeypatch):
    def crash(path, mode):
        raise KeyError("SCAYLE token 0xdeadbeef rejected")

    monkeypatch.setattr(document_job, "convert_document", crash)
    entry = entries(post_ap(client, make_ap()).json())[FILE_A]
    assert entry["error"] == "The document could not be converted"


@pytest.mark.parametrize("change, message", [
    (lambda ap: ap["ap"]["nodes"].pop(1), "exactly one Document_Convert_Operator"),
    (lambda ap: ap["ap"].update(edges=[e for e in ap["ap"]["edges"]
                                       if not (e["from"] == OPERATOR and e["labels"] == ["input"])]),
     "no input cr:FileObject"),
    (lambda ap: ap["ap"].update(edges=[e for e in ap["ap"]["edges"]
                                       if not (e["from"] == OPERATOR and e["labels"] == ["output"])]),
     "No Markdown ResultType output node"),
    (lambda ap: ap["ap"]["nodes"].append({"id": "second", "labels": ["ResultType"],
                                          "properties": {"name": "markdown"}}) or
     ap["ap"]["edges"].append({"from": OPERATOR, "to": "second", "labels": ["output"]}),
     "2 Markdown ResultType output nodes"),
    (lambda ap: ap["state"].update({OPERATOR: {"inputs": {"fileObjectIds": FILE_A}}}),
     "must be a list of ids"),
    (lambda ap: ap["ap"]["nodes"][1]["properties"].update(mode="turbo"), "Unknown mode"),
    (lambda ap: ap["ap"]["nodes"].append({"id": OTHER_DATASET, "labels": ["sc:Dataset"]}) or
     ap["ap"]["edges"].append({"from": OTHER_DATASET, "to": FILE_A, "labels": ["distribution"]}),
     "several datasets"),
    (lambda ap: ap.pop("ap"), "under 'ap'"),
])
def test_malformed_ap_is_422(client, change, message):
    ap = make_ap()
    change(ap)
    response = post_ap(client, ap)
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_too_many_files_is_422(client, monkeypatch):
    monkeypatch.setenv("DOCUMENT_MAX_FILES", "1")
    assert post_ap(client, make_ap(files=(FILE_A, FILE_B))).status_code == 422


# --- FileObject lookup -------------------------------------------------------------------

def test_moma_gets_the_callers_token_and_correlation_id(client, moma):
    token = make_token()
    post_ap(client, make_ap(), headers={**auth(token), "x-tracking-correlation": "corr-1"})
    (url, headers), = moma.calls
    assert url == f"https://moma.test/moma2/v1/api/nodes/{FILE_A}"
    assert headers["Authorization"] == f"Bearer {token}"
    assert headers["x-tracking-correlation"] == "corr-1"


def test_s3_and_mounted_content_urls_both_map(client, converted, storage):
    assert post_ap(client, make_ap(files=(FILE_A, FILE_B))).status_code == 200
    folder = storage / "dataset" / DATASET
    assert converted == [str(folder / "129.pdf"), str(folder / "130.pdf")]


def test_a_content_url_in_the_ap_is_ignored(client, converted, storage):
    ap = make_ap(file_properties={"contentUrl": f"s3://dataset/{OTHER_DATASET}/secret.pdf",
                                  "encodingFormat": "application/pdf"})
    assert post_ap(client, ap).status_code == 200
    assert converted == [str(storage / "dataset" / DATASET / "129.pdf")]


@pytest.mark.parametrize("encoding, url", [
    ("text/csv", f"s3://dataset/{DATASET}/129.pdf"),
    ("application/pdf", f"s3://dataset/{DATASET}/notes.csv"),
])
def test_a_non_pdf_gets_an_error_and_the_other_files_are_converted(client, moma, converted,
                                                                   encoding, url):
    moma.add_pdf(FILE_A, url, encoding=encoding)
    response = post_ap(client, make_ap(files=(FILE_A, FILE_B)))
    assert response.status_code == 200
    value = markdown_node(response.json())["properties"]["value"]
    assert [e["fileObjectId"] for e in value] == [FILE_A, FILE_B]
    assert value[0] == {"fileObjectId": FILE_A,
                        "error": f"FileObject {FILE_A} is not a PDF (encodingFormat {encoding!r}); "
                                 f"only PDFs are converted"}
    assert value[1]["markdown"] == "# 130.pdf Μαθηματικά"
    assert [p.rsplit("/", 1)[-1] for p in converted] == ["130.pdf"]


def test_a_non_pdf_of_another_dataset_still_fails_the_request(client, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{OTHER_DATASET}/notes.docx",
                 encoding="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response = post_ap(client, make_ap())
    assert response.status_code == 400
    assert response.json()["code"] == "FILE_NOT_IN_DATASET"


def test_a_non_pdf_needs_the_grant_like_any_file(client, gateway, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{DATASET}/notes.docx", encoding="application/msword")
    gateway.grants[DATASET] = {"dg_ds-browse"}
    assert post_ap(client, make_ap()).status_code == 403


def test_a_node_that_is_no_file_object_is_400(client, moma):
    moma.nodes[FILE_A]["labels"] = ["dg:DatabaseConnection"]
    assert post_ap(client, make_ap()).status_code == 400


def test_unknown_or_hidden_file_object_is_404(client, moma):
    del moma.nodes[FILE_A]
    response = post_ap(client, make_ap())
    assert response.status_code == 404
    assert FILE_A in response.json()["detail"]


def test_moma_unreachable_is_424(client, moma):
    moma.down = True
    assert post_ap(client, make_ap()).status_code == 424


@pytest.mark.parametrize("url", [
    f"s3://dataset/{DATASET}/../{OTHER_DATASET}/secret.pdf",
    f"/s3/dataset/{DATASET}/escape.pdf",          # a symlink out of the dataset storage
    "/etc/passwd.pdf",
    "s3://scratchpad/x.pdf",
    "relative/path.pdf",
])
def test_paths_outside_the_dataset_storage_are_refused(client, moma, storage, tmp_path, url):
    (tmp_path / "outside.pdf").write_bytes(b"%PDF")
    (storage / "dataset" / DATASET / "escape.pdf").symlink_to(tmp_path / "outside.pdf")
    moma.add_pdf(FILE_A, url)
    assert post_ap(client, make_ap()).status_code == 400


def test_a_file_of_another_dataset_is_refused(client, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{OTHER_DATASET}/secret.pdf")
    response = post_ap(client, make_ap())
    assert response.status_code == 400
    assert DATASET in response.json()["detail"]
    # Without a dataset in the AP, any file of the dataset storage is allowed.
    assert post_ap(client, make_ap(dataset=None)).status_code == 200


def test_missing_file_is_404(client, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{DATASET}/gone.pdf")
    assert post_ap(client, make_ap()).status_code == 404


def test_unreadable_or_too_long_pdf_gets_an_error_on_the_file(client, moma, monkeypatch):
    moma.add_pdf(FILE_A, f"s3://dataset/{DATASET}/broken.pdf")
    response = post_ap(client, make_ap(files=(FILE_A, FILE_B)))
    assert response.status_code == 200
    broken = entries(response.json())[FILE_A]
    assert broken["error"] == f"The PDF of FileObject {FILE_A} cannot be opened"
    assert len(broken["sha256"]) == 64
    assert entries(response.json())[FILE_B]["markdown"]

    moma.add_pdf(FILE_A, f"s3://dataset/{DATASET}/129.pdf")
    monkeypatch.setenv("DOCUMENT_MAX_PAGES", "2")
    response = post_ap(client, make_ap())
    assert response.status_code == 200
    assert "3 pages" in entries(response.json())[FILE_A]["error"]


def test_dataset_storage_not_configured_is_503(client, monkeypatch):
    monkeypatch.delenv("DATA_ROOT_PATH")
    assert post_ap(client, make_ap()).status_code == 503


# --- cache, Ray and time -------------------------------------------------------------------

def test_a_second_request_is_served_from_the_cache(client, ray, redis):
    first = post_ap(client, make_ap()).json()
    assert len(ray.submitted) == 1
    (key, _), = redis.values.items()
    assert key.startswith("document_markdown:") and key.endswith(":quality:glm-5.3-flash")
    assert redis.ttls[key] == 30 * 24 * 3600

    second = post_ap(client, make_ap()).json()
    assert len(ray.submitted) == 1
    assert markdown_node(second) == markdown_node(first)
    # Another mode is another conversion.
    post_ap(client, make_ap(mode="fast"))
    assert len(ray.submitted) == 2


def test_the_same_content_is_converted_once(client, ray, moma):
    moma.add_pdf(FILE_B, f"s3://dataset/{DATASET}/129.pdf")
    returned = post_ap(client, make_ap(files=(FILE_A, FILE_B))).json()
    assert len(ray.submitted) == 1
    assert entries(returned)[FILE_A]["markdown"] == entries(returned)[FILE_B]["markdown"]


def test_degraded_or_failed_conversions_are_not_cached(client, monkeypatch, redis, ray):
    monkeypatch.setattr(document_job, "convert_document", lambda path, mode: ConvertResult(
        markdown="partly", pages=3, mode=mode, model="glm-5.3-flash", fallback_pages=[2]))
    returned = post_ap(client, make_ap()).json()
    assert entries(returned)[FILE_A]["fallbackPages"] == [2]
    assert redis.values == {}

    def fail(path, mode):
        raise TranscriptionError("The vision model could not transcribe any page")

    monkeypatch.setattr(document_job, "convert_document", fail)
    post_ap(client, make_ap())
    assert redis.values == {}


def test_redis_down_still_converts(client, monkeypatch, ray):
    def down():
        raise ConnectionError("redis is down")

    monkeypatch.setattr(markdown_cache, "get_redis_client", down)
    assert post_ap(client, make_ap()).status_code == 200
    assert len(ray.submitted) == 1


def test_timeout_is_504_and_the_tasks_keep_running(client, ray):
    ray.finish = False
    response = post_ap(client, make_ap())
    assert response.status_code == 504
    assert "retry later" in response.json()["detail"]
    assert not ray.cancelled


def test_ray_down_is_503(client, monkeypatch, ray):
    monkeypatch.setattr(documents.ray_client, "ensure_connection", lambda: False)
    assert post_ap(client, make_ap()).status_code == 503


def test_cached_files_need_no_ray(client, monkeypatch, ray):
    post_ap(client, make_ap())
    monkeypatch.setattr(documents.ray_client, "ensure_connection", lambda: False)
    assert post_ap(client, make_ap()).status_code == 200


def test_two_requests_are_processed_concurrently(app, ray):
    # Each request waits on Ray until the other one waits too: served one after
    # the other, the first would wait alone and time out.
    barrier = threading.Barrier(2, timeout=5)
    ray.wait_hook = barrier.wait

    async def both():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await asyncio.gather(
                http.post("/documents/convert4ap", json=make_ap(files=(FILE_A,)), headers=auth()),
                http.post("/documents/convert4ap", json=make_ap(files=(FILE_B,)), headers=auth()),
            )

    first, second = asyncio.run(both())
    assert first.status_code == second.status_code == 200


# --- the plain endpoint --------------------------------------------------------------------

def test_convert_without_an_ap(client, moma):
    del moma.nodes[FILE_B]
    response = client.post("/documents/convert", headers=auth(), json={
        "fileObjectIds": [FILE_A, FILE_A], "mode": "fast", "datasetId": DATASET})
    assert response.status_code == 200
    (file,) = response.json()["files"]
    assert file["fileObjectId"] == FILE_A
    assert file["markdown"] == "# 129.pdf Μαθηματικά"
    assert file["error"] is None and file["model"] == ""

    response = client.post("/documents/convert", headers=auth(), json={"fileObjectIds": [FILE_B]})
    assert response.status_code == 404


def test_convert_reports_a_non_pdf_on_the_file(client, moma):
    moma.add_pdf(FILE_B, f"s3://dataset/{DATASET}/notes.csv", encoding="text/csv")
    response = client.post("/documents/convert", headers=auth(),
                           json={"fileObjectIds": [FILE_A, FILE_B], "mode": "fast"})
    assert response.status_code == 200
    first, second = response.json()["files"]
    assert first["markdown"] and first["error"] is None
    assert second["fileObjectId"] == FILE_B and second["markdown"] is None
    assert "not a PDF" in second["error"] and second["sha256"] is None


@pytest.mark.parametrize("body", [{}, {"fileObjectIds": []}, {"fileObjectIds": [FILE_A], "mode": "turbo"},
                                  {"fileObjectIds": [FILE_A], "datasetId": "../x"}])
def test_convert_rejects_bad_requests(client, body):
    assert client.post("/documents/convert", headers=auth(), json=body).status_code == 422


# --- authentication ---------------------------------------------------------------------

def test_missing_token_is_401(client):
    response = client.post("/documents/convert4ap", json=make_ap())
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("token", [
    make_token(audience="dataset-recsys-api"),
    make_token(issuer="https://evil.test/realms/dev"),
    make_token(key=OTHER_KEY),
    make_token(expires_in=-60),
    "not-a-jwt",
])
def test_invalid_tokens_are_401(client, token):
    assert post_ap(client, make_ap(), headers=auth(token)).status_code == 401


def test_unsigned_token_is_401(client):
    token = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 60,
                        "realm_access": {"roles": ["dg_admin"]}}, key=None, algorithm="none")
    assert post_ap(client, make_ap(), headers=auth(token)).status_code == 401


def test_missing_role_is_403(client, moma):
    response = post_ap(client, make_ap(), headers=auth(make_token(roles=["offline_access"])))
    assert response.status_code == 403
    assert moma.calls == []


@pytest.mark.parametrize("role", ["user", "dg_user", "dg_system", "dg_admin", "dg_dataset-curator"])
def test_allowed_and_privileged_roles_pass(client, role):
    assert post_ap(client, make_ap(), headers=auth(make_token(roles=[role]))).status_code == 200


def test_allowed_roles_are_configurable(client, monkeypatch):
    monkeypatch.setenv("DOCUMENTS_ALLOWED_ROLES", "mathe_service")
    assert post_ap(client, make_ap(), headers=auth(make_token(roles=["dg_user"]))).status_code == 403
    assert post_ap(client, make_ap(),
                   headers=auth(make_token(roles=["mathe_service"]))).status_code == 200


def test_identity_provider_down_is_503(client, monkeypatch):
    def unreachable(issuer, verify_ssl):
        raise jwt.PyJWKClientConnectionError("connection refused")

    monkeypatch.setattr(document_auth, "_jwks_client", unreachable)
    assert post_ap(client, make_ap()).status_code == 503


def test_auth_can_be_turned_off(client, monkeypatch, moma):
    monkeypatch.setenv("DOCUMENTS_AUTH_ENABLED", "false")
    assert client.post("/documents/convert4ap", json=make_ap()).status_code == 200
    assert "Authorization" not in moma.calls[0][1]


def test_profiler_auth_switch_does_not_open_the_document_endpoints(client, monkeypatch):
    monkeypatch.setenv("ENABLE_AUTH", "false")
    assert client.post("/documents/convert4ap", json=make_ap()).status_code == 401


# --- the Ray task, on its own ----------------------------------------------------------------

def test_the_task_caches_a_good_conversion(redis, converted):
    answer = document_job.convert_and_cache("/s3/dataset/x/a.pdf", "quality", "key-1", FILE_A)
    assert answer["result"]["markdown"] == "# a.pdf Μαθηματικά"
    assert ConvertResult.model_validate_json(redis.values["key-1"]).mode == ConversionMode.QUALITY


# --- environment hosts are configuration, not code ----------------------------------

def test_a_missing_issuer_is_503_not_a_built_in_realm(client, monkeypatch):
    monkeypatch.delenv("OIDC_ISSUER_URL")
    response = client.post("/documents/convert", headers=auth(), json={"fileObjectIds": [FILE_B]})
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"]


def test_a_missing_moma_url_is_503_not_a_built_in_host(client, monkeypatch):
    monkeypatch.delenv("MOMA_API_URL")
    response = client.post("/documents/convert", headers=auth(), json={"fileObjectIds": [FILE_B]})
    assert response.status_code == 503
    assert "MoMa" in response.json()["detail"]


# --- common error format (dg-feature-tracking#9) ---------------------------------------------

def assert_error(response, status, code, visibility):
    body = response.json()
    assert response.status_code == status, body
    assert body["source"] == "dg-dataset-profiler"
    assert (body["code"], body["visibility"]) == (code, visibility)
    assert body["message"] and body["detail"] == body["message"]
    assert body["correlationId"] == response.headers["x-tracking-correlation"]
    return body


def test_errors_use_the_common_format(client, moma):
    assert_error(post_ap(client, make_ap(files=("nope",))), 404, "FILE_OBJECT_NOT_FOUND", "user")


def test_moma_error_object_is_forwarded_in_causes(client, moma):
    root = {"source": "graph-db", "code": "DOWN", "visibility": "system", "message": "graph down"}
    moma.answer = (500, {"source": "moma-management", "code": "NODE_LOOKUP_FAILED",
                         "visibility": "system", "message": "lookup failed", "causes": [root]})
    body = assert_error(post_ap(client, make_ap()), 424, "MOMA_ERROR", "system")
    assert body["context"] == {"fileObjectId": FILE_A}
    assert body["causes"] == [
        {"statusCode": 500, "source": "moma-management", "code": "NODE_LOOKUP_FAILED",
         "visibility": "system", "message": "lookup failed"},
        root,
    ]


def test_a_moma_body_that_is_no_error_object_is_not_copied(client, moma):
    moma.answer = (502, "<html>Bad gateway at 10.0.0.7:8080</html>")
    response = post_ap(client, make_ap())
    body = assert_error(response, 424, "MOMA_ERROR", "system")
    assert body["causes"] == [{"statusCode": 502, "source": "moma-management", "code": "UPSTREAM_ERROR",
                               "visibility": "system",
                               "message": "moma-management answered 502 without an error object"}]
    assert "10.0.0.7" not in response.text


def test_moma_404_error_object_is_kept_as_the_cause(client, moma):
    moma.answer = (404, {"source": "moma-management", "code": "NOT_FOUND", "visibility": "user",
                         "message": "No such node"})
    body = assert_error(post_ap(client, make_ap()), 404, "FILE_OBJECT_NOT_FOUND", "user")
    assert body["causes"][0]["code"] == "NOT_FOUND" and body["causes"][0]["statusCode"] == 404


def test_auth_errors_have_codes(client):
    response = client.post("/documents/convert", json={"fileObjectIds": [FILE_A]})
    assert_error(response, 401, "AUTH_TOKEN_MISSING", "system")
    assert response.headers["www-authenticate"] == "Bearer"
    response = client.post("/documents/convert", json={"fileObjectIds": [FILE_A]},
                           headers=auth(make_token(roles=("offline_access",))))
    body = assert_error(response, 403, "AUTH_ROLE_REQUIRED", "user")
    assert "dg_user" in body["context"]["roles"]


def test_limits_are_in_the_context(client, monkeypatch):
    monkeypatch.setenv("DOCUMENT_MAX_FILES", "1")
    body = assert_error(post_ap(client, make_ap(files=(FILE_A, FILE_B))), 422, "TOO_MANY_FILES", "user")
    assert body["context"] == {"requested": 2, "max": 1}


def test_validation_errors_list_the_fields(client):
    response = client.post("/documents/convert", headers=auth(), json={"mode": "turbo"})
    body = response.json()
    assert response.status_code == 422
    assert (body["source"], body["code"], body["visibility"]) == (
        "dg-dataset-profiler", "VALIDATION_ERROR", "user")
    fields = {e["field"] for e in body["context"]["errors"]}
    assert fields == {"fileObjectIds", "mode"}
    assert isinstance(body["detail"], list)      # FastAPI's own list, kept for older callers


def test_a_generated_correlation_id_is_sent_to_moma(client, moma):
    response = post_ap(client, make_ap())
    (_, headers), = moma.calls
    assert headers["x-tracking-correlation"] == response.headers["x-tracking-correlation"]


# --- dataset grants (issue #47, A4) -------------------------------------------------------

def convert(client, files=(FILE_A,), **kwargs):
    return client.post("/documents/convert", headers=kwargs.pop("headers", auth()),
                       json={"fileObjectIds": list(files), "mode": "fast"}, **kwargs)


def test_convert4ap_needs_the_search_grant(client, gateway, converted):
    gateway.grants[DATASET] = {"dg_ds-browse"}
    response = post_ap(client, make_ap())
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "DATASET_GRANT_REQUIRED" and body["visibility"] == "user"
    assert body["context"] == {"grant": "dg_ds-search", "datasetIds": [DATASET]}
    assert converted == []

    gateway.grants[DATASET] = {"dg_ds-browse", "dg_ds-search"}
    assert post_ap(client, make_ap()).status_code == 200


def test_convert_needs_the_download_grant(client, gateway):
    gateway.grants[DATASET] = {"dg_ds-browse", "dg_ds-search"}
    response = convert(client)
    assert response.status_code == 403
    assert response.json()["context"] == {"grant": "dg_ds-download", "datasetIds": [DATASET]}

    gateway.grants[DATASET].add("dg_ds-download")
    assert convert(client).status_code == 200


def test_the_gateway_gets_the_callers_token_once_for_all_files(client, gateway):
    token = make_token()
    response = post_ap(client, make_ap(files=(FILE_A, FILE_B)),
                       headers={**auth(token), "x-tracking-correlation": "grant-check-1"})
    assert response.status_code == 200
    ((url, headers, ids),) = gateway.calls
    assert url == f"{GATEWAY}/api/principal/me/context-grants/dataset"
    assert headers["Authorization"] == f"Bearer {token}"
    assert headers["x-tracking-correlation"] == "grant-check-1"
    assert ids == [DATASET]


def test_every_dataset_needs_the_grant(client, gateway, moma):
    moma.add_pdf(FILE_B, f"s3://dataset/{OTHER_DATASET}/secret.pdf")
    gateway.grants[OTHER_DATASET] = {"dg_ds-browse"}
    response = convert(client, files=(FILE_A, FILE_B))
    assert response.status_code == 403
    assert response.json()["context"]["datasetIds"] == [OTHER_DATASET]


def test_the_grant_is_checked_before_the_file_is_read(client, gateway, moma):
    moma.add_pdf(FILE_A, f"s3://dataset/{DATASET}/broken.pdf")
    gateway.grants[DATASET] = set()
    assert post_ap(client, make_ap()).status_code == 403


def test_a_file_outside_a_dataset_folder_is_refused(client, gateway, moma, storage):
    shutil.copy(PDF, storage / "dataset" / "shared.pdf")
    moma.add_pdf(FILE_A, "s3://dataset/shared.pdf")
    response = post_ap(client, make_ap(dataset=None))
    assert response.status_code == 403
    assert response.json()["context"]["datasetIds"] == []


@pytest.mark.parametrize("role", ["dg_admin", "dg_system", "dg_dataset-curator"])
def test_privileged_callers_need_no_grant(client, gateway, monkeypatch, role):
    gateway.grants = {}
    monkeypatch.delenv("GATEWAY_API_URL")
    headers = auth(make_token(roles=[role]))
    assert post_ap(client, make_ap(), headers=headers).status_code == 200
    assert convert(client, headers=headers).status_code == 200
    assert gateway.calls == []


def test_no_grant_check_when_auth_is_off(client, gateway, monkeypatch):
    monkeypatch.setenv("DOCUMENTS_AUTH_ENABLED", "false")
    gateway.grants = {}
    assert client.post("/documents/convert", json={"fileObjectIds": [FILE_A]}).status_code == 200
    assert gateway.calls == []


def test_the_grants_are_configurable(client, gateway, monkeypatch):
    monkeypatch.setenv("DOCUMENTS_CONVERT4AP_GRANT", "dg_ds-download")
    gateway.grants[DATASET] = {"dg_ds-search"}
    assert post_ap(client, make_ap()).json()["context"]["grant"] == "dg_ds-download"


def test_gateway_unreachable_is_424(client, gateway):
    gateway.down = True
    assert post_ap(client, make_ap()).json()["code"] == "GATEWAY_UNREACHABLE"


def test_gateway_error_is_424_with_its_cause(client, gateway):
    gateway.answer = (401, {"source": "dg-app-api", "code": "UNAUTHENTICATED", "visibility": "system",
                            "message": "Not authenticated"})
    response = post_ap(client, make_ap())
    assert response.status_code == 424
    body = response.json()
    assert body["code"] == "GATEWAY_ERROR"
    assert body["causes"][0] == {"statusCode": 401, "source": "dg-app-api",
                                 "code": "UNAUTHENTICATED", "visibility": "system",
                                 "message": "Not authenticated"}


def test_gateway_not_configured_is_503(client, monkeypatch):
    monkeypatch.delenv("GATEWAY_API_URL")
    assert post_ap(client, make_ap()).json()["code"] == "SERVICE_NOT_CONFIGURED"
