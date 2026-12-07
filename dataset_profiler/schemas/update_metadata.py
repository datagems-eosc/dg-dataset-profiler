from typing import Annotated, List, Optional

from pydantic import BaseModel, ConfigDict, StringConstraints

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# Request field -> top-level key of the CDD profile file.
CDD_KEYS = {
    "name": "name",
    "headline": "headline",
    "description": "description",
    "keywords": "keywords",
    "fields_of_science": "field_of_science",
}


class UpdateMetadataRequest(BaseModel):
    """
    New top-level metadata of an onboarded dataset, for its CDD profile file.

    The names are those of `/profiler/trigger_profile`'s `profile_specification`.
    Every field is optional: only the fields sent, and not `null`, are rewritten.
    Any other field (`license`, `doi`, `country`, ...) is accepted and ignored, so
    the caller may send the whole top-level record or only what changed.

    ## Attributes
    * **name** (Optional[str]): Name of the dataset, not empty
    * **headline** (Optional[str]): Short headline, not empty
    * **description** (Optional[str]): Description, not empty
    * **keywords** (Optional[List[str]]): Keywords; `[]` removes them all
    * **fields_of_science** (Optional[List[str]]): Fields of science; written as `field_of_science`

    ## Example
    ```json
    {
      "description": "Student answers to MathE questions, February 2019 to December 2023.",
      "keywords": ["math", "student", "higher education", "assessment"]
    }
    ```
    """
    model_config = ConfigDict(extra="ignore")

    name: Optional[NonEmptyText] = None
    headline: Optional[NonEmptyText] = None
    description: Optional[NonEmptyText] = None
    keywords: Optional[List[str]] = None
    fields_of_science: Optional[List[str]] = None

    def cdd_updates(self) -> dict:
        """The CDD profile keys to rewrite, with their new values."""
        return {CDD_KEYS[field]: value
                for field, value in self.model_dump(exclude_none=True).items()
                if field in CDD_KEYS}
