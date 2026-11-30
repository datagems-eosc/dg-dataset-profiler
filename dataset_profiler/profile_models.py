import json
import os
import uuid
from collections import defaultdict
from pathlib import Path
from typing import List

from dataset_profiler.dataset_restructurer import restructure_dataset
from dataset_profiler.dataset_specification import (
    DatasetSpecification,
)
from dataset_profiler.profile_components.constants import (
    CONTEXT_TEMPLATE,
    REFERENCES_TEMPLATE,
)
from dataset_profiler.profile_components.dateset_top_level import (
    DatasetTopLevel,
)
from dataset_profiler.profile_components.distribution import (
    DistributionFileObject,
    DistributionFileSet,
    DistributionDatabaseConnection,
    get_distribution_of_file_object,
    get_distribution_of_file_set,
    get_distribution_of_database_connection,
    get_distributions_of_tables_in_db, get_file_objects_of_file_set,
    get_original_format,
    dataset_file_totals,
)
from dataset_profiler.profile_components.record_set.csv.csv_record_set import CSVRecordSet
from dataset_profiler.profile_components.record_set.db.db_distribution import (
    get_added_distributions,
    get_db_ids_from_distributions,
)
from dataset_profiler.profile_components.record_set.db.database_connector import (
    check_requested_endpoint,
)
from dataset_profiler.profile_components.record_set.db.db_record_set import DBRecordSet
from dataset_profiler.profile_components.record_set.pdf.pdf_record_set import PdfRecordSet
from dataset_profiler.profile_components.record_set.record_set_abc import (
    RecordSet,
)
from dataset_profiler.profile_components.record_set.record_set_extractor import (
    extract_record_sets_of_file_objects,
    extract_record_sets_of_file_sets,
    extract_record_sets_of_database_connections, extract_record_sets_of_file_objects_in_file_sets,
)
from dataset_profiler.profile_components.record_set.text.text_record_set import TextRecordSet
from dataset_profiler.profile_components.record_set.json.json_record_set import (
    JSONRecordSet,
    is_json_record_sets_enabled,
)
from dataset_profiler.utilities import get_file_objects
from dataset_profiler.configs.config_logging import logger
from dotenv import load_dotenv

load_dotenv()

DATASET_ROOT_PATH = os.environ.get("DATA_ROOT_PATH", "")


class DatasetProfile:
    def __init__(self, dataset_specification: dict, restructure: bool = False):
        self.dataset_specification = DatasetSpecification(dataset_specification)
        self.data_connectors = self.dataset_specification.data_connectors
        self.record_sets_per_file_object = {}
        self.distribution_path = None
        for connector in self.data_connectors:
            if (
                connector["type"] == "RawDataPath"
                and self.distribution_path is not None
            ):
                logger.warning(
                    f"Only one RawDataPath connector is supported. "
                    f"Using {self.distribution_path} and ignoring {connector['path']}."
                )
                continue
            if connector["type"] == "RawDataPath":
                self.distribution_path = DATASET_ROOT_PATH + connector["dataset_id"]

        if self.distribution_path is not None:
            if restructure:
                restructure_dataset(self.distribution_path)
            self.file_objects, self.file_sets = get_file_objects(self.distribution_path)
        else:
            self.file_objects, self.file_sets = [], []
        self.databases_objects = [
            {
                "database_name": connector["database_name"],
                "protocol": connector["protocol"],
                "engine": connector["engine"],
                "host": connector["host"],
                "port": connector["port"],
                "file_object_id": str(uuid.uuid4()),
                # Shown to the semantic type annotator: table and column names alone
                # are often too terse ("tp" in ERA5-Land is total precipitation).
                "dataset_context": {
                    "dataset": self.dataset_specification.name,
                    "description": self.dataset_specification.description,
                },
            }
            for connector in self.data_connectors
            if connector["type"] == "DatabaseConnection"
        ]

        self.dataset_top_level = DatasetTopLevel(
            dataset_id=self.dataset_specification.id,
            name=self.dataset_specification.name,
            description=self.dataset_specification.description,
            conforms_to="",
            cite_as=self.dataset_specification.citeAs,
            license=self.dataset_specification.license,
            url=self.dataset_specification.url,
            version="",
            headline=self.dataset_specification.headline,
            keywords=self.dataset_specification.keywords,
            field_of_science=self.dataset_specification.fieldOfScience,
            in_language=self.dataset_specification.inLanguage,
            country=self.dataset_specification.country,
            date_published=self.dataset_specification.datePublished,
            access=self.dataset_specification.access,
            uploaded_by=self.dataset_specification.uploadedBy,
        )

        # Distribution
        self.distributions: (
            List[
                DistributionFileObject
                | DistributionFileSet
                | DistributionDatabaseConnection
            ]
            | None
        ) = None
        self.file_sets_distributions = None
        self.database_connector_distributions = None
        self.file_object_distributions = None
        self.file_object_of_set_distributions = None

        # RecordSet
        self.record_sets: List[RecordSet] | None = None

    def extract_distributions(
        self,
    ) -> List[
        DistributionFileObject | DistributionFileSet | DistributionDatabaseConnection
    ]:
        file_object_distributions = []
        if self.distribution_path is not None:
            file_object_distributions = [
                get_distribution_of_file_object(
                    self.distribution_path + file_object["path"], file_object["id"]
                )
                for file_object in self.file_objects
            ]
        # The contentUrl keeps the request's host and port, but the profiler
        # connects with its own settings: flag any disagreement (log only).
        for db_connector in self.databases_objects:
            check_requested_endpoint(
                engine=db_connector["engine"],
                database_name=db_connector["database_name"],
                host=db_connector["host"],
                port=db_connector["port"],
                dataset_id=self.dataset_specification.id,
            )
        database_connector_distributions = [
            get_distribution_of_database_connection(
                connection_id=db_connector["file_object_id"],
                database_name=db_connector["database_name"],
                protocol=db_connector["protocol"],
                engine=db_connector["engine"],
                host=db_connector["host"],
                port=db_connector["port"],
            )
            for db_connector in self.databases_objects
        ]
        database_table_distributions = []
        for db_distribution in database_connector_distributions:
            database_table_distributions += get_distributions_of_tables_in_db(
                database_name=db_distribution.name,
                database_distribution_id=db_distribution.id,
                engine=db_distribution.engine
            )
        database_connector_distributions += database_table_distributions

        file_sets_distributions = []
        file_object_of_set_distributions = []
        if self.distribution_path is not None:
            for file_set in self.file_sets:
                # Get the distribution for the current file set
                dist = get_distribution_of_file_set(
                    self.distribution_path + file_set["path"],
                    file_set["id"],
                    relative_path=file_set["path"],
                )
                file_sets_distributions.append(dist)

                # Fetch objects for this specific distribution
                file_objects = get_file_objects_of_file_set(
                    contained_in_id=dist.id,
                    file_set_path=self.distribution_path + file_set["path"]
                )

                # Flatten the list of file objects and add them to the main list of distributions
                for item in file_objects:
                    file_object_of_set_distributions.append(item)

        self.file_sets_distributions = file_sets_distributions
        self.database_connector_distributions = database_connector_distributions
        self.file_object_distributions = file_object_distributions
        self.file_object_of_set_distributions = file_object_of_set_distributions

        logger.info(
            "Extracted distributions",
            num_file_object_distributions=len(file_object_distributions),
            num_database_connector_distributions=len(database_connector_distributions),
            num_file_set_distributions=len(file_sets_distributions),
            num_file_object_of_set_distributions=len(file_object_of_set_distributions),
        )

        return (
            file_sets_distributions
            + database_connector_distributions
            + file_object_distributions
            + file_object_of_set_distributions
        )

    def extract_record_sets(self) -> List[RecordSet]:
        logger.info("Extracting record sets", distribution_path=self.distribution_path)
        record_sets = []

        if self.distribution_path is not None:
            # The content hashes of the distribution seed the samples.
            file_hashes = {
                d.id: d.sha256_check for d in (self.file_object_distributions or [])
                if d.sha256_check
            }
            record_sets += extract_record_sets_of_file_objects(
                self.file_objects, self.distribution_path, file_hashes=file_hashes
            )

        if self.distributions is not None:
            record_sets += extract_record_sets_of_database_connections(
                self.databases_objects, self.distributions
            )

        if self.file_object_of_set_distributions is not None:
            record_sets += extract_record_sets_of_file_objects_in_file_sets(
                self.file_object_of_set_distributions, self.distribution_path
            )

        logger.info("Extracted record sets", num_record_sets=len(record_sets))
        return record_sets

    def to_dict_light(self):
        if self.distributions is None:
            self.distributions = self.extract_distributions()
        # Unsupported file types are listed here too -- see
        # `get_distribution_of_file_object` -- they just carry no record set.
        distributions = [distribution.to_dict() for distribution in self.distributions]
        return {
            "@context": {**CONTEXT_TEMPLATE, **REFERENCES_TEMPLATE},
            **self.dataset_top_level.to_dict(),
            **dataset_file_totals(distributions),
            "distribution": distributions,
        }

    def to_dict(self):
        if self.distributions is None:
            self.distributions = self.extract_distributions()
        if self.record_sets is None:
            self.record_sets = self.extract_record_sets()

        record_set_list = []
        include_json = is_json_record_sets_enabled()
        for record_set in self.record_sets:
            if isinstance(record_set, JSONRecordSet) and not include_json:
                # Off only when MoMa cannot yet store JSON fields; the CDD
                # profile keeps them either way.
                continue
            if isinstance(record_set, DBRecordSet):
                # In case of a relational database we want to flatten the tables of the db into independent tables
                record_set_list.extend(record_set.to_dict())
            else:
                record_set_list.append(record_set.to_dict())
        distributions = [distribution.to_dict() for distribution in self.distributions]
        for record_set in self.record_sets:
            if record_set.inject_distribution:
                distributions.append(record_set.inject_distribution)
        profile_dict = {
            "@context": {**CONTEXT_TEMPLATE, **REFERENCES_TEMPLATE},
            **self.dataset_top_level.to_dict(),
            **dataset_file_totals(distributions),
            "distribution": distributions,
            "recordSet": record_set_list,
        }

        # db_ids_with_file_obj_ids = get_db_ids_from_distributions(
        #     profile_dict["distribution"]
        # )
        # for db_id, file_obj_id in db_ids_with_file_obj_ids:
        #     profile_dict["distribution"].extend(
        #         get_added_distributions(profile_dict["recordSet"], db_id, file_obj_id)
        #     )

        return profile_dict

    def to_dict_cdd(self):
        if self.distributions is None:
            self.distributions = self.extract_distributions()
        if self.record_sets is None:
            self.record_sets = self.extract_record_sets()
        distributions_and_record_sets = match_distributions_with_record_sets(self.distributions, self.record_sets)

        files = []
        matched_distribution_ids = set()
        for matched_dist_and_record_set in distributions_and_record_sets:
            dist = matched_dist_and_record_set["distribution"]
            record_sets = matched_dist_and_record_set["record_sets"]
            matched_distribution_ids.add(dist.id)

            if dist.encoding_format in ["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                       "application/vnd.ms-excel"]:
                # Data quality is deliberately absent here: it is reported only
                # in the heavy MoMa profile, not in the CDD profile.
                tables = [{
                    "name": record_set.name,
                    "description": record_set.description,
                    "columns": [column.to_dict_cdd() for column in record_set.fields]
                } for record_set in record_sets]
                files.append(
                    {
                        "file_object_id": dist.id,
                        "original_format": get_original_format(dist.content_url),
                        "source_file": dist.content_url,
                        "name": dist.name,
                        "description": dist.description,
                        "keywords": [],
                        "tables": tables
                    }
                )
            else:
                if len(record_sets) > 1:
                    logger.error("Unexpected length of records sets when generating CDD profile",
                                 file_object_id=dist.id, num_record_sets=len(record_sets))
                files.append(record_sets[0].to_dict_cdd())

        db_connection_ids = {
            dist.id for dist in self.distributions
            if isinstance(dist, DistributionDatabaseConnection)
        }
        for dist in self.distributions:
            if isinstance(dist, DistributionFileObject) and dist.id not in matched_distribution_ids:
                if dist.contained_in in db_connection_ids:
                    continue
                files.append({
                    "file_object_id": dist.id,
                    "original_format": get_original_format(dist.content_url),
                    "source_file": dist.content_url,
                    "name": dist.name,
                    "description": dist.description,
                    "keywords": [],
                })

        return {
            **self.dataset_top_level.to_dict_cdd(),
            "files": files
        }


    def to_json_str(self):
        return json.dumps(self.to_dict(), indent=3)


def match_distributions_with_record_sets(distributions, record_sets) -> list[dict]:
    matched_distributions = {}
    distribution_id_index = {distribution.id: distribution for distribution in distributions}
    for record_set in record_sets:
        if isinstance(record_set, (CSVRecordSet, PdfRecordSet, TextRecordSet, JSONRecordSet)):
            distribution = distribution_id_index.get(record_set.file_object_id)
            if record_set.file_object_id not in matched_distributions:
                matched_distributions[record_set.file_object_id] = {
                    "distribution": distribution,
                    "record_sets": [record_set],
                }
            else:
                matched_distributions[record_set.file_object_id]["record_sets"].append(record_set)
        elif isinstance(record_set, DBRecordSet):
            db_connection_distribution = distribution_id_index.get(record_set.file_object_id)
            matched_distributions[record_set.file_object_id] = {
                "distribution": db_connection_distribution,
                "record_sets": [record_set],
            }
        else:
            logger.warning(
                "Record set type not covered when matching distributions",
                record_set_type=type(record_set).__name__,
            )

    return list(matched_distributions.values())
