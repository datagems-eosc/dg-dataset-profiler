"""POST /profiler/update_metadata/{dataset_id}: rewrite the CDD profile's top-level metadata
(dg-feature-tracking#3)."""

import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dataset_profiler.errors import install_error_handling
from dataset_profiler.job_manager import cdd_profile, job_storing
from dataset_profiler.routes import profiler

DATASET_ID = "8930240b-a0e8-46e7-ace8-aab2b42fcc01"
FILES = [{"file_object_id": "f1", "name": "answers.csv", "description": "Answers",
          "keywords": [], "tables": [{"name": "answers", "columns": [{"name": "id"}]}]}]
ORIGINAL = {
    "@id": DATASET_ID,
    "content_url": f"/s3/dataset/{DATASET_ID}",
    "name": "Mathematics Learning Assessment",
    "headline": "Assessing mathematics learning.",
    "description": "Student answers from the MathE platform.",
    "keywords": ["math", "student"],
    "field_of_science": ["MATHEMATICS"],
    "files": FILES,
}


@pytest.fixture
def redis_paths(monkeypatch):
    """The Redis cdd_profile_path hash, in memory."""
    paths = {}
    monkeypatch.setattr(job_storing, "get_cdd_profile_path", paths.get)
    monkeypatch.setattr(job_storing, "store_cdd_profile_path", paths.__setitem__)
    return paths


@pytest.fixture
def profile_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CDD_PROFILE_PATH", f"{tmp_path}/")
    return tmp_path


@pytest.fixture
def profile_file(profile_dir, redis_paths):
    path = profile_dir / f"{DATASET_ID}.json"
    path.write_text(json.dumps(ORIGINAL))
    redis_paths[DATASET_ID] = str(path)
    return path


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTH", "false")
    app = FastAPI()
    app.include_router(profiler.router)
    install_error_handling(app)
    return TestClient(app, raise_server_exceptions=False)


def update(client, body, dataset_id=DATASET_ID):
    return client.post(f"/profiler/update_metadata/{dataset_id}", json=body)


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code
    return body


def read(path):
    return json.loads(path.read_text())


def test_every_field_is_rewritten_and_the_rest_kept(client, profile_file):
    body = {"name": "MathE answers", "headline": "New headline", "description": "New description",
            "keywords": ["algebra"], "fields_of_science": ["MATHEMATICS", "EDUCATIONAL_SCIENCES"]}
    response = update(client, body)

    assert response.status_code == 200, response.text
    assert response.json() == {"cdd_profile_path": str(profile_file)}
    assert read(profile_file) == {
        **ORIGINAL, "name": "MathE answers", "headline": "New headline",
        "description": "New description", "keywords": ["algebra"],
        "field_of_science": ["MATHEMATICS", "EDUCATIONAL_SCIENCES"],
    }
    assert list(read(profile_file)) == list(ORIGINAL)  # key order kept


def test_only_the_fields_sent_change(client, profile_file):
    assert update(client, {"description": "Only this"}).status_code == 200
    assert read(profile_file) == {**ORIGINAL, "description": "Only this"}


def test_fields_of_science_is_written_as_field_of_science(client, profile_file):
    update(client, {"fields_of_science": ["PHYSICS"]})
    profile = read(profile_file)
    assert profile["field_of_science"] == ["PHYSICS"]
    assert "fields_of_science" not in profile


def test_other_top_level_fields_are_ignored(client, profile_file):
    response = update(client, {"description": "New", "license": "MIT", "doi": "10.1/x",
                               "country": "GR", "id": DATASET_ID})
    assert response.status_code == 200
    assert read(profile_file) == {**ORIGINAL, "description": "New"}


@pytest.mark.parametrize("body", [{}, {"name": None, "keywords": None}, {"license": "MIT"}],
                         ids=["empty", "nulls", "only-ignored-fields"])
def test_nothing_to_write_leaves_the_file_untouched(client, profile_file, body):
    before = profile_file.read_bytes()
    mtime = os.stat(profile_file).st_mtime_ns
    response = update(client, body)
    assert response.status_code == 200
    assert response.json() == {"cdd_profile_path": str(profile_file)}
    assert profile_file.read_bytes() == before
    assert os.stat(profile_file).st_mtime_ns == mtime


def test_an_empty_list_clears_the_keywords(client, profile_file):
    update(client, {"keywords": []})
    assert read(profile_file)["keywords"] == []


def test_text_is_stripped(client, profile_file):
    update(client, {"name": "  Padded name  "})
    assert read(profile_file)["name"] == "Padded name"


@pytest.mark.parametrize("body", [{"description": ""}, {"description": "   "}, {"name": ""},
                                  {"keywords": "math"}, {"keywords": ["math", 1]}],
                         ids=["empty", "blank", "empty-name", "keywords-not-list", "keyword-not-str"])
def test_invalid_fields_are_422(client, profile_file, body):
    before = profile_file.read_bytes()
    assert_error(update(client, body), 422, "VALIDATION_ERROR")
    assert profile_file.read_bytes() == before


def test_a_dataset_id_that_is_not_a_uuid_is_422(client, redis_paths):
    body = assert_error(update(client, {"description": "x"}, dataset_id="not-a-uuid"),
                        422, "INVALID_DATASET_ID")
    assert body["context"] == {"datasetId": "not-a-uuid"}


def test_a_dataset_without_a_profile_is_404(client, profile_dir, redis_paths):
    body = assert_error(update(client, {"description": "x"}), 404, "CDD_PROFILE_NOT_FOUND")
    assert body["context"] == {"datasetId": DATASET_ID}


def test_a_redis_entry_whose_file_is_gone_is_404(client, profile_file):
    profile_file.unlink()
    assert_error(update(client, {"description": "x"}), 404, "CDD_PROFILE_NOT_FOUND")


def test_a_file_without_a_redis_entry_is_used_and_the_entry_stored_again(client, profile_file,
                                                                          redis_paths):
    redis_paths.clear()
    response = update(client, {"description": "Found by its default path"})
    assert response.status_code == 200
    assert read(profile_file)["description"] == "Found by its default path"
    assert redis_paths == {DATASET_ID: str(profile_file)}


def test_an_uppercase_id_finds_the_lowercase_profile(client, profile_file):
    assert update(client, {"description": "x"}, dataset_id=DATASET_ID.upper()).status_code == 200


@pytest.mark.parametrize("content", ["[1, 2]", "not json", ""], ids=["list", "garbage", "empty"])
def test_a_file_that_is_not_a_json_object_is_500(client, profile_file, content):
    profile_file.write_text(content)
    body = assert_error(update(client, {"description": "x"}), 500, "CDD_PROFILE_UNREADABLE")
    assert str(profile_file) not in json.dumps(body)
    assert profile_file.read_text() == content


def test_the_same_request_twice_gives_the_same_bytes(client, profile_file):
    body = {"description": "Again", "keywords": ["a", "b"]}
    update(client, body)
    first = profile_file.read_bytes()
    update(client, body)
    assert profile_file.read_bytes() == first


def test_a_failed_replace_keeps_the_original_and_leaves_no_temp_file(client, profile_file,
                                                                     monkeypatch):
    before = profile_file.read_bytes()

    def failing_replace(src, dst):
        raise OSError("rename not supported")

    monkeypatch.setattr(cdd_profile.os, "replace", failing_replace)
    assert_error(update(client, {"description": "x"}), 500, "INTERNAL_ERROR")
    assert profile_file.read_bytes() == before
    assert [p.name for p in profile_file.parent.iterdir()] == [profile_file.name]


def test_the_write_keeps_non_ascii_text_readable(client, profile_file):
    update(client, {"description": "Δεδομένα μαθηματικών"})
    assert read(profile_file)["description"] == "Δεδομένα μαθηματικών"


def test_a_missing_token_is_401_when_auth_is_on(client, profile_file, monkeypatch):
    monkeypatch.setenv("ENABLE_AUTH", "true")
    assert_error(update(client, {"description": "x"}), 401, "AUTH_TOKEN_MISSING")
    assert read(profile_file) == ORIGINAL
