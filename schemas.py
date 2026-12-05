"""Validated data models shared by the announcement workflow and A2A service."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

AnnouncementTone = Literal["Formal", "Professional", "Friendly"]
ANNOUNCEMENT_TONES: tuple[AnnouncementTone, ...] = (
    "Formal",
    "Professional",
    "Friendly",
)


class EventRecord(BaseModel):
    """Official event facts; frozen so application code cannot edit them."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    event_name: str = Field(min_length=1)
    date: str = Field(min_length=1)
    start_time: str = Field(min_length=1)
    end_time: str = Field(min_length=1)
    venue: str = Field(min_length=1)
    entry_fee: str = Field(min_length=1)
    registration_deadline: str = Field(min_length=1)


class Discrepancy(BaseModel):
    field: str
    expected: str
    found: str
    type: str


class SemanticReview(BaseModel):
    """Strict schema for the local Fact Checker LLM response."""

    model_config = ConfigDict(extra="forbid")

    unsupported_claims: list[str]
    explanation: str


class FactCheckReport(BaseModel):
    request_id: str
    verdict: Literal["PASS", "FAIL"]
    discrepancies: list[Discrepancy] = Field(default_factory=list)
    missing_details: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    explanation: str


class RevisionEntry(BaseModel):
    revision_number: int = Field(ge=1)
    draft_text: str
    source: Literal["Writer", "Coordinator"]
    verdict: Literal["PASS", "FAIL"]
    discrepancies: list[Discrepancy]
    timestamp: str
    a2a_request_id: str


def load_event_record(path: Path) -> tuple[EventRecord, str]:
    """Load, validate, and hash the exact authoritative JSON bytes."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"Cannot read official event record at {path}: {exc}") from exc

    try:
        payload = json.loads(raw)
        record = EventRecord.model_validate(payload)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise ValueError(f"Invalid official event record at {path}: {exc}") from exc

    return record, hashlib.sha256(raw).hexdigest()
