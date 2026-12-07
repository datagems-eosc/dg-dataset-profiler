"""The CDD profile file: one JSON file per dataset, read by Cross-Dataset Discovery.

Profiling writes it whole (``profile_job``). ``POST /profiler/update_metadata``
rewrites its top-level keys after a metadata edit (dg-feature-tracking#3).

CDD may read the file while it is written, so every write goes to a temporary
file in the same directory that then replaces the target: a reader sees the
old file or the new one, never half of one.
"""

import json
import os
import uuid
from pathlib import Path
from typing import Optional

from dataset_profiler.configs.config_logging import logger
from dataset_profiler.errors import ServiceError
from dataset_profiler.job_manager import job_storing


def default_cdd_profile_path(dataset_id: str) -> str:
    return os.getenv("CDD_PROFILE_PATH", "") + dataset_id + ".json"


def resolve_cdd_profile_path(dataset_id: str) -> Optional[str]:
    """The dataset's CDD profile file, or None if it has none.

    The path is the Redis ``cdd_profile_path`` entry. Without an entry, a file at
    the default path is used and the entry is stored again.
    """
    path = job_storing.get_cdd_profile_path(dataset_id)
    if path is not None:
        if Path(path).is_file():
            return path
        logger.warning("CDD profile path in Redis points to a missing file",
                       dataset_id=dataset_id, cdd_profile_path=path)
        return None

    path = default_cdd_profile_path(dataset_id)
    if Path(path).is_file():
        logger.warning("CDD profile file has no Redis entry, storing it again",
                       dataset_id=dataset_id, cdd_profile_path=path)
        job_storing.store_cdd_profile_path(dataset_id, path)
        return path
    return None


def write_cdd_profile(path: str, profile: dict) -> None:
    """Write the profile to ``path`` through a temporary file in the same directory."""
    target = Path(path)
    temp = target.with_name(f".{target.name}.tmp-{uuid.uuid4().hex}")
    try:
        with open(temp, "w") as f:
            json.dump(profile, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def update_cdd_top_level(path: str, updates: dict) -> None:
    """Set the given top-level keys of the CDD profile at ``path``; keep every other key.

    Raises ServiceError ``CDD_PROFILE_UNREADABLE`` if the file is not a JSON object.
    """
    try:
        with open(path) as f:
            profile = json.load(f)
    except (UnicodeDecodeError, json.JSONDecodeError) as ex:
        logger.error("CDD profile file is not valid JSON", cdd_profile_path=path, error=str(ex))
        profile = None
    if not isinstance(profile, dict):
        logger.error("CDD profile file does not hold a JSON object", cdd_profile_path=path)
        raise ServiceError("CDD_PROFILE_UNREADABLE",
                           "The dataset's CDD profile file cannot be read.")

    profile.update(updates)
    write_cdd_profile(path, profile)
