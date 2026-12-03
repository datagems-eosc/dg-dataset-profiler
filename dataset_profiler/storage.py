"""The bucket's mount, and the ``s3://`` URL of a file the profiler read through it.

The profiler reads a dataset's files through the bucket's mount on its pods
(``/s3/dataset/<id>/...``), but the profile names them by their URL in the
bucket (``s3://dataset/<id>/...``), the form the Dataset's ``archivedAt`` uses.
Which pod mounts the bucket where is deployment configuration, not part of the
file's name (dg-dataset-profiler#49).
"""

import os

DEFAULT_S3_MOUNT = "/s3"


def s3_mount() -> str:
    """Where the bucket is mounted: ``s3://X`` is ``<mount>/X``.

    ``S3_MOUNT``, default ``/s3``. ``DOCUMENT_S3_MOUNT``, the name used before
    profiles used it too, is still read.
    """
    mount = os.environ.get("S3_MOUNT") or os.environ.get("DOCUMENT_S3_MOUNT") or DEFAULT_S3_MOUNT
    return mount.rstrip("/")


def storage_url(path: str) -> str:
    """The ``s3://`` URL of a path under the bucket's mount; any other value as it is.

    ``/s3/dataset/<id>/a.csv`` is ``s3://dataset/<id>/a.csv``. A path outside
    the mount, such as a local test folder, a table name or ``""``, is returned
    unchanged.
    """
    mount = s3_mount()
    if mount and path.startswith(mount + "/"):
        return "s3://" + path[len(mount) + 1:]
    return path
