from __future__ import annotations

import hashlib

import pytest

from config import EVENT_RECORD_PATH
from scripts.run_demo import run_scenario_a


@pytest.mark.integration
def test_conflicting_seed_is_fixed_and_passes(
    integration_services: None,
) -> None:
    original_hash = hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest()
    result = run_scenario_a()
    history = result["approved_state"]["revision_history"]
    assert [item["verdict"] for item in history] == ["FAIL", "PASS"]
    assert history[0]["source"] == "Writer"
    assert {item["field"] for item in history[0]["discrepancies"]} >= {
        "venue",
        "entry_fee",
    }
    assert result["approved_state"]["final_status"] == "APPROVED"
    assert result["approved_state"]["record_hash"] == original_hash
    assert hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest() == original_hash
