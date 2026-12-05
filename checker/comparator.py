"""Deterministic comparison of extracted draft facts against the official record."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from checker.normalizer import expected_facts, extract_facts
from schemas import Discrepancy, EventRecord

FIELD_LABELS = {
    "event_name": "Event name",
    "date": "Event date",
    "time_range": "Event time",
    "venue": "Venue",
    "entry_fee": "Entry fee",
    "registration_deadline": "Registration deadline",
}


class DeterministicResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    discrepancies: tuple[Discrepancy, ...]
    missing_details: tuple[str, ...]
    extracted: dict[str, str | None]
    expected: dict[str, str]


def compare_draft(record: EventRecord, draft: str) -> DeterministicResult:
    expected = expected_facts(record)
    extracted = extract_facts(draft, record)
    discrepancies: list[Discrepancy] = []
    missing: list[str] = []

    for field, expected_value in expected.items():
        found = extracted[field]
        if found is None:
            missing.append(FIELD_LABELS[field])
            discrepancies.append(
                Discrepancy(
                    field=field,
                    expected=expected_value,
                    found="",
                    type="missing",
                )
            )
        elif found != expected_value:
            discrepancies.append(
                Discrepancy(
                    field=field,
                    expected=expected_value,
                    found=found,
                    type="mismatch",
                )
            )

    return DeterministicResult(
        discrepancies=tuple(discrepancies),
        missing_details=tuple(missing),
        extracted=extracted,
        expected=expected,
    )
