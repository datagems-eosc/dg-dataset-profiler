"""Files are named by their s3:// URL in the profile, not by the bucket's mount path.

dg-dataset-profiler#49: FileObjects were profiled with ``/s3/dataset/<id>/...``,
where the bucket happens to be mounted on the profiler's pods, as their
``contentUrl``. That is not a URL, and only a pod mounting the bucket at
``/s3`` can use it. The profile now gives ``s3://dataset/<id>/...``, the form
the Dataset's ``archivedAt`` uses, while the profiler itself still reads the
files through the mount.
"""

import pytest

from dataset_profiler.profile_components.distribution import (
    DistributionFileObject,
    DistributionFileSet,
)
from dataset_profiler.profile_models import DatasetProfile
from dataset_profiler.storage import s3_mount, storage_url

DATASET_ID = "729f8932-8300-4ac5-a71e-b41904ca7433"


@pytest.fixture(autouse=True)
def default_mount(monkeypatch):
    monkeypatch.delenv("S3_MOUNT", raising=False)
    monkeypatch.delenv("DOCUMENT_S3_MOUNT", raising=False)


@pytest.mark.parametrize(
    ("path", "url"),
    [
        (f"/s3/dataset/{DATASET_ID}/stations_list.csv", f"s3://dataset/{DATASET_ID}/stations_list.csv"),
        (f"/s3/dataset/{DATASET_ID}/pdfs", f"s3://dataset/{DATASET_ID}/pdfs"),
        (f"/s3/dataset/{DATASET_ID}", f"s3://dataset/{DATASET_ID}"),
        # Not under the mount: left alone.
        ("/home/user/datasets/a.csv", "/home/user/datasets/a.csv"),
        ("/s3data/a.csv", "/s3data/a.csv"),
        ("/s3", "/s3"),
        ("ds_weather.public.observations", "ds_weather.public.observations"),
        (f"s3://dataset/{DATASET_ID}/a.csv", f"s3://dataset/{DATASET_ID}/a.csv"),
        ("", ""),
    ],
)
def test_storage_url(path, url):
    assert storage_url(path) == url


def test_the_mount_is_configurable(monkeypatch):
    monkeypatch.setenv("S3_MOUNT", "/mnt/bucket/")
    assert s3_mount() == "/mnt/bucket"
    assert storage_url("/mnt/bucket/dataset/x/a.csv") == "s3://dataset/x/a.csv"
    assert storage_url("/s3/dataset/x/a.csv") == "/s3/dataset/x/a.csv"


def test_the_document_mount_setting_is_still_read(monkeypatch):
    monkeypatch.setenv("DOCUMENT_S3_MOUNT", "/mnt/docs")
    assert s3_mount() == "/mnt/docs"
    monkeypatch.setenv("S3_MOUNT", "/mnt/bucket")
    assert s3_mount() == "/mnt/bucket"


def test_file_object_and_file_set_give_the_url_but_keep_the_path():
    path = f"/s3/dataset/{DATASET_ID}/cities.csv"
    file_object = DistributionFileObject("f1", "cities.csv", content_url=path)
    file_set = DistributionFileSet("s1", "pdfs", content_url=f"/s3/dataset/{DATASET_ID}/pdfs", includes="pdfs")

    assert file_object.to_dict()["contentUrl"] == f"s3://dataset/{DATASET_ID}/cities.csv"
    assert file_set.to_dict()["contentUrl"] == f"s3://dataset/{DATASET_ID}/pdfs"
    # The profiler opens the file through this path.
    assert file_object.content_url == path


@pytest.fixture
def mounted_dataset(tmp_path, monkeypatch):
    """A dataset under a stand-in for the bucket's mount, as on the profiler's pods."""
    mount = tmp_path / "s3"
    root = mount / "dataset" / DATASET_ID
    (root / "tables").mkdir(parents=True)
    (root / "data.csv").write_text("a,b\n1,2\n3,4\n")
    (root / "tables" / "notes.txt").write_text("Some notes.")

    monkeypatch.setenv("S3_MOUNT", str(mount))
    data_root = f"{mount}/dataset/"
    monkeypatch.setattr("dataset_profiler.profile_models.DATASET_ROOT_PATH", data_root)
    monkeypatch.setattr("dataset_profiler.profile_components.dateset_top_level.DATASET_ROOT_PATH", data_root)
    return {
        "id": DATASET_ID,
        "data_connectors": [{"type": "RawDataPath", "dataset_id": f"{DATASET_ID}/"}],
        "name": "n",
        "description": "d",
        "headline": "h",
        "citeAs": "",
        "country": "PT",
        "datePublished": "2025-08-23",
        "fieldOfScience": [],
        "inLanguage": ["en"],
        "keywords": [],
        "license": "CC0 1.0",
        "url": "",
        "access": "PUBLIC",
        "uploadedBy": "ADMIN",
    }, root


def test_profile_names_files_by_their_s3_url(mounted_dataset):
    specification, root = mounted_dataset
    profile = DatasetProfile(specification)
    light = profile.to_dict_light()
    urls = {entry["name"]: entry["contentUrl"] for entry in light["distribution"]}

    assert light["archivedAt"] == f"s3://dataset/{DATASET_ID}"
    assert urls == {
        "data.csv": f"s3://dataset/{DATASET_ID}/data.csv",
        "tables": f"s3://dataset/{DATASET_ID}/tables",
        "notes.txt": f"s3://dataset/{DATASET_ID}/tables/notes.txt",
    }
    # Every file is still read, and listed in the CDD profile, by its mounted path.
    paths = {d.name: d.content_url for d in profile.distributions}
    assert paths["data.csv"] == f"{root}/data.csv"
    assert paths["notes.txt"] == f"{root}/tables/notes.txt"
