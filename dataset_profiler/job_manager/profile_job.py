import os
import uuid

import ray
from structlog.contextvars import bind_contextvars, clear_contextvars

from dataset_profiler.schemas.specification import ProfileSpecificationEndpoint
from dataset_profiler.job_manager.job_storing import store_job_status, JobStatus, store_job_response, \
    ProfilesResponse, store_cdd_profile_path
from dataset_profiler.job_manager.cdd_profile import default_cdd_profile_path, write_cdd_profile
from dataset_profiler.profile_models import DatasetProfile
from dataset_profiler.profile_components.record_set.document_description import document_llm_time_budget
from dataset_profiler.configs.config_logging import logger


def endpoint_specification_to_dataset(specification: ProfileSpecificationEndpoint) -> dict:
    for connector in specification.data_connectors:
        if connector.type == 'RawDataPath':
            connector.dataset_id = os.getenv('MOUNT_POINT', '') + connector.dataset_id + '/'

    return {
        "id": str(specification.id),
        "citeAs": specification.cite_as,
        "country": specification.country,
        "datePublished": specification.date_published,
        "description": specification.description,
        "fieldOfScience": specification.fields_of_science,
        "headline": specification.headline,
        "inLanguage": specification.languages,
        "keywords": specification.keywords,
        "license": specification.license,
        "name": specification.name,
        "url": specification.published_url,
        "access": "NOT IMPLEMENTED",
        "uploadedBy": specification.uploaded_by,
        "data_connectors": [connector.model_dump() for connector in specification.data_connectors]
    }


@ray.remote
def profile_job(job_id: str, specification: dict, only_light_profile: bool = False) -> None:
    # Tag every log line emitted anywhere in this task (including deep in the
    # profiling core) with the job/dataset id so a single job is filterable in
    # Lens. Ray reuses worker processes, so we must clear the context afterwards.
    clear_contextvars()
    bind_contextvars(job_id=job_id, dataset_id=specification.get("id"))
    try:
        logger.info("Initiating profiling", only_light_profile=only_light_profile,
                    specification=specification)
        store_job_status(job_id, status=JobStatus.STARTING)
        profile = DatasetProfile(specification)
        logger.info("Parsed dataset specification")

        # Calculate the light profile (dataset head, dataset distributions)
        # Assigned, not just called: to_dict_light() only reuses
        # self.distributions, so discarding the result built every distribution
        # twice -- and each file's content is hashed for its sha256.
        profile.distributions = profile.extract_distributions()
        light_profile = profile.to_dict_light()
        logger.info("Generated light dataset profile")

        store_job_response(job_id, ProfilesResponse(
            moma_profile_light=light_profile,
            moma_profile_heavy={},
            cdd_profile={},
        ))
        store_job_status(job_id, status=JobStatus.LIGHT_PROFILE_READY)

        # Calculate the heavy profiles (record sets, cdd profile)
        if only_light_profile:
            logger.info("Only light profiler was requested")
            return None

        # Assigned, not just called: extract_record_sets() returns the list without
        # storing it, and to_dict() only reuses self.record_sets. Discarding the
        # result made every job extract twice -- doubling the LLM calls for
        # semantic annotation and data quality detection.
        # Caps the total LLM time spent on document keywords and summaries;
        # documents past the budget get none (DOCUMENT_LLM_TIME_BUDGET_SECONDS).
        with document_llm_time_budget():
            profile.record_sets = profile.extract_record_sets()
        heavy_profile = profile.to_dict()
        cdd_profile = profile.to_dict_cdd()
        cdd_profile_path = default_cdd_profile_path(specification["id"])

        logger.info("Writing CDD profile to disk", cdd_profile_path=cdd_profile_path)
        # Through a temporary file: CDD may be reading the previous profile.
        write_cdd_profile(cdd_profile_path, cdd_profile)

        store_cdd_profile_path(specification["id"], cdd_profile_path)

        store_job_response(job_id, ProfilesResponse(
            moma_profile_light=light_profile,
            moma_profile_heavy=heavy_profile,
            cdd_profile={
                "path": cdd_profile_path
            },
        ))
        store_job_status(job_id, status=JobStatus.HEAVY_PROFILES_READY)
        logger.info("Generated heavy dataset profile")
    except Exception as ex:
        logger.exception("Profiling job failed on ray runner", error=str(ex))
        store_job_status(job_id, status=JobStatus.FAILED)
        raise ex
    finally:
        clear_contextvars()
    return None


if __name__ == "__main__":
    spec = endpoint_specification_to_dataset(
        ProfileSpecificationEndpoint(
            id=uuid.UUID("8930240b-a0e8-46e7-ace8-aab2b42fcc01"),
            cite_as="",
            country="PT",
            data_uri="tests/assets/mathe_assessment/data/",
            date_published="24-05-2025",
            description="This dataset was extracted from the MathE platform, an online educational platform developed to support mathematics teaching and learning in higher education. It contains 546 student responses to questions on several mathematical topics. Each record corresponds to an individual answer and includes the following features: Student ID, Student Country, Question ID, Type of Answer (correct or incorrect), Question Level (basic or advanced based on the assessment of the contributing professor), Math Topic (broader mathematical area of the question), Math Subtopic, and Question Keywords. The data spans from February 2019 to December 2023.",
            fields_of_science=[
                "MATHEMATICS"
            ],
            headline="Dataset for Assessing Mathematics Learning in Higher Education.",
            languages=[
                "en"
            ],
            keywords=[
                "math",
                "student",
                "higher education"
            ],
            license="CC0 1.0",
            name="Mathematics Learning Assessment",
            published_url="https://dados.ipb.pt//dataset.xhtml?persistentId=doi:10.34620/dadosipb/PW3OWY",
            uploaded_by="ADMIN"
        )
    )
    profile_job("test_job_id", spec)
