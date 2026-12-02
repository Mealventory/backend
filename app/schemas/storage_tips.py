from datetime import date
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator


class StorageTipOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    advice_type: Literal["storage_quality"]
    storage_zone: Literal["pantry", "fridge", "freezer"]
    tip: str = Field(min_length=1, max_length=240)
    caveat: str | None = Field(default=None, max_length=240)
    source_name: str = Field(min_length=1, max_length=120)
    source_url: AnyHttpUrl
    last_reviewed: date

    @field_validator("source_url")
    @classmethod
    def require_secure_source(cls, value):
        if value.scheme != "https":
            raise ValueError("Storage tip sources must use HTTPS")
        return value


class StorageTipsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    catalogue_version: str
    matched_food: str | None = None
    tips: list[StorageTipOut] = Field(max_length=2)
