from pathlib import Path

import pytest

from checker.comparator import compare_draft
from checker.normalizer import (
    extract_candidate_record_from_draft,
    normalize_date,
    normalize_fee,
    normalize_time,
)
from schemas import EventRecord, load_event_record

RECORD_PATH = Path(__file__).parents[1] / "data" / "event_record.json"
CORRECT_DRAFT = (
    "Join us for the Agentic AI Workshop on 20 November 2026 from 10 AM to 12 PM "
    "at Seminar Hall 2. Entry fee is Free. Register by 18 November 2026."
)


def official_record() -> EventRecord:
    return load_event_record(RECORD_PATH)[0]


def test_correct_draft_matches_all_required_facts() -> None:
    result = compare_draft(official_record(), CORRECT_DRAFT)
    assert result.discrepancies == ()
    assert result.missing_details == ()


def test_markdown_formatted_venue_label_is_normalized() -> None:
    draft = (
        "# Agentic AI Workshop\n"
        "**Date & time:** 20 November 2026, 10:00 AM to 12:00 PM\n"
        "**Venue:** Seminar Hall 2\n"
        "**Entry fee:** Free\n"
        "**Registration deadline:** 18 November 2026\n"
        "Join us!"
    )
    assert compare_draft(official_record(), draft).discrepancies == ()


def test_wrong_labeled_event_name_is_a_mismatch() -> None:
    draft = (
        "# Other Workshop\n"
        "**Event:** Other Workshop\n"
        "**Date & time:** 20 November 2026, 10:00 AM to 12:00 PM\n"
        "**Venue:** Seminar Hall 2\n"
        "**Entry fee:** Free\n"
        "**Registration deadline:** 18 November 2026"
    )
    result = compare_draft(official_record(), draft)
    assert any(item.field == "event_name" and item.type == "mismatch" for item in result.discrepancies)


def test_wrong_venue_and_fee_are_reported() -> None:
    draft = CORRECT_DRAFT.replace("Seminar Hall 2", "Seminar Hall 1").replace(
        "Free", "\u20b9100"
    )
    result = compare_draft(official_record(), draft)
    assert {item.field for item in result.discrepancies} == {"venue", "entry_fee"}
    assert result.extracted["entry_fee"] == "\u20b9100"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10 AM", "10:00 AM"),
        ("10:00 a.m.", "10:00 AM"),
        ("12 PM", "12:00 PM"),
    ],
)
def test_time_normalization(text: str, expected: str) -> None:
    assert normalize_time(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Free", "Free"),
        ("No fee", "Free"),
        ("\u20b90", "Free"),
        ("INR 100", "\u20b9100"),
    ],
)
def test_fee_normalization(text: str, expected: str) -> None:
    assert normalize_fee(text) == expected


def test_date_normalization_accepts_month_first_format() -> None:
    assert normalize_date("November 20, 2026") == "2026-11-20"


def test_missing_record_field_is_a_validation_error(tmp_path: Path) -> None:
    record_path = tmp_path / "event_record.json"
    record_path.write_text('{"event_name":"Missing venue"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid official event record"):
        load_event_record(record_path)


def test_deadline_label_without_registration_word_is_recognized() -> None:
    draft = (
        "Agentic AI Workshop on 20 November 2026 from 10 AM to 12 PM "
        "at Seminar Hall 2. Entry fee is Free. Deadline: 18 November 2026."
    )
    result = compare_draft(official_record(), draft)
    assert result.discrepancies == ()
    assert result.extracted["registration_deadline"] == "2026-11-18"


def test_extract_candidate_record_from_draft_preserves_edits() -> None:
    edited_draft = (
        "# Hackathon Event\n\n"
        "**Event:**Hackathon Event\n"
        "**Date & time:** 30 November 2026, 10:00 AM to 12:00 PM\n"
        "**Venue:** Seminar Hall 3\n"
        "**Entry fee:** ₹100\n"
        "**Registration deadline:** 25 November 2026\n\n"
        "Join us for coding!"
    )
    candidate = extract_candidate_record_from_draft(edited_draft, official_record())
    assert candidate.event_name == "Hackathon Event"
    assert candidate.date == "30 November 2026"
    assert candidate.start_time == "10:00 AM"
    assert candidate.end_time == "12:00 PM"
    assert candidate.venue == "Seminar Hall 3"
    assert candidate.entry_fee == "₹100"
    assert candidate.registration_deadline == "25 November 2026"
