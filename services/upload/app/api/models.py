"""Request bodies (``openapi.yaml`` components). Unknown fields are rejected
(``additionalProperties: false``).

``contentType``, the upper bound of ``sizeBytes`` and of ``durationSeconds`` are BR-LIM
rules checked by ``services/limits.py`` (422), not here (400), as the contract requires.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

Title = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(max_length=5000)]
PartNumber = Annotated[int, Field(ge=1, le=10_000, strict=True)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=False)


class CreateUploadRequest(_Body):
    title: Title
    description: Description = ""
    file_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    content_type: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    size_bytes: Annotated[int, Field(ge=1, strict=True)]
    duration_seconds: Annotated[int, Field(ge=1, strict=True)] | None = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, value: str) -> str:
        # catalog.videos also requires btrim(title) <> ''.
        if not value.strip():
            raise PydanticCustomError("length", "title must not be blank")
        return value


class RefreshUploadUrlsRequest(_Body):
    part_numbers: Annotated[list[PartNumber], Field(min_length=1, max_length=10_000)] | None = None

    @field_validator("part_numbers")
    @classmethod
    def _unique(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and len(set(value)) != len(value):
            raise PydanticCustomError("unique", "partNumbers must be unique")
        return value


class CompletedPartIn(_Body):
    part_number: PartNumber
    e_tag: Annotated[str, StringConstraints(min_length=1, max_length=1024)] = Field(alias="eTag")


class CompleteMultipartRequest(_Body):
    parts: Annotated[list[CompletedPartIn], Field(min_length=1, max_length=10_000)]
