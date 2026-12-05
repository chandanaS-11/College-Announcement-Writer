from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from a2a_server import a2a_client
from schemas import load_event_record

RECORD_PATH = Path(__file__).parents[1] / "data" / "event_record.json"


@pytest.mark.integration
def test_real_a2a_client_resolves_card_and_returns_report(
    integration_services: None,
) -> None:
    record, _ = load_event_record(RECORD_PATH)
    request_id = str(uuid.uuid4())
    report = a2a_client.verify_over_a2a(
        record,
        (
            "Agentic AI Workshop. Date & time: 20 November 2026, "
            "10:00 AM to 12:00 PM. Venue: Seminar Hall 2. Entry fee: Free. "
            "Registration deadline: 18 November 2026. Join us!"
        ),
        request_id=request_id,
    )
    assert report.request_id == request_id
    assert report.verdict == "PASS"


def test_a2a_server_down_returns_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    record, _ = load_event_record(RECORD_PATH)
    monkeypatch.setattr(a2a_client, "A2A_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(a2a_client, "A2A_RETRY_ATTEMPTS", 1)
    with pytest.raises(
        a2a_client.A2AServerUnavailableError,
        match=r"A2A server unavailable at http://127\.0\.0\.1:1",
    ):
        a2a_client.verify_over_a2a(record, "not sent")
