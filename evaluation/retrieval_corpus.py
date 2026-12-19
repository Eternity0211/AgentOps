"""Label-free input contract for the isolated synthetic retrieval benchmark."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    incident_id: str = Field(pattern=r"^[0-9a-f]{20}$")
    tenant: Literal["shop-a", "shop-b"]
    service: str = Field(pattern=r"^[a-z-]{2,40}$")


class Observation(Record):
    observed_at: AwareDatetime
    symptoms: str = Field(min_length=8, max_length=256)


class History(Record):
    closed_at: AwareDatetime | None
    state: Literal["CLOSED", "RESOLVED"]
    confirmed: bool
    summary: str = Field(min_length=8, max_length=256)

    @model_validator(mode="after")
    def check_closure(self) -> History:
        if (self.closed_at is None) != (self.state == "RESOLVED"):
            raise ValueError("history closure and lifecycle disagree")
        return self


class Corpus(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["synthetic-retrieval/1.0.0"]
    split: Literal["development", "holdout"]
    queries: tuple[Observation, ...] = Field(min_length=1)
    histories: tuple[History, ...] = Field(min_length=1)

    @field_validator("queries", "histories")
    @classmethod
    def unique_incidents(
        cls, rows: tuple[Observation | History, ...]
    ) -> tuple[Observation | History, ...]:
        if len({x.incident_id for x in rows}) != len(rows):
            raise ValueError("duplicate incident within collection")
        return rows

    @model_validator(mode="after")
    def require_utc(self) -> Corpus:
        stamps: list[datetime] = [x.observed_at for x in self.queries]
        stamps.extend(h.closed_at for h in self.histories if h.closed_at is not None)
        if any(stamp.utcoffset() != timedelta(0) for stamp in stamps):
            raise ValueError("expected UTC")
        return self
