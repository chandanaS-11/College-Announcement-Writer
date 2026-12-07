"""Run the two real Writer/A2A/coordinator demonstrations."""

from __future__ import annotations

import asyncio
import hashlib
import sys
import uuid
from typing import Any

from a2a_server.a2a_client import health_check
from config import EVENT_RECORD_PATH
from schemas import load_event_record
from workflow.graph import resume_workflow, start_workflow

CONFLICTING_DRAFT = (
    "Join us for the Agentic AI Workshop on 20 November 2026 from 10 AM to 12 PM "
    "at Seminar Hall 1. Entry fee is \u20b9100. Register by 18 November 2026."
)


def _passing_draft() -> str:
    record, _ = load_event_record(EVENT_RECORD_PATH)
    return (
        f"{record.event_name}. Date & time: {record.date}, {record.start_time} to "
        f"{record.end_time}. Venue: {record.venue}. Entry fee: {record.entry_fee}. "
        f"Registration deadline: {record.registration_deadline}. Join us!"
    )


def run_scenario_a() -> dict[str, Any]:
    """Conflict seed -> deterministic FAIL -> Writer correction -> approval."""
    thread_id, checked_state = start_workflow(
        initial_draft=CONFLICTING_DRAFT,
        thread_id=f"demo-conflict-{uuid.uuid4()}",
    )
    if checked_state["final_status"] != "PENDING_APPROVAL":
        raise RuntimeError(
            "Scenario A did not reach coordinator approval: "
            f"{checked_state['final_status']}"
        )
    approved_state = resume_workflow(thread_id, {"decision": "APPROVE"})
    return {
        "thread_id": thread_id,
        "checked_state": checked_state,
        "approved_state": approved_state,
    }


def run_scenario_b() -> dict[str, Any]:
    """Passing draft -> coordinator venue error -> Writer restoration -> approval."""
    thread_id, passing_state = start_workflow(
        initial_draft=_passing_draft(),
        thread_id=f"demo-human-edit-{uuid.uuid4()}",
    )
    edited_draft = passing_state["current_draft"].replace(
        "Seminar Hall 2",
        "Seminar Hall 1",
    )
    if edited_draft == passing_state["current_draft"]:
        raise RuntimeError("Scenario B could not apply the requested venue edit.")
    failed_edit_state = resume_workflow(
        thread_id,
        {"decision": "REQUEST_EDITS", "edit_text": edited_draft},
    )
    if failed_edit_state["final_status"] != "NEEDS_REVIEW":
        raise RuntimeError(
            "Scenario B did not surface the failed coordinator edit for review: "
            f"{failed_edit_state['final_status']}"
        )
    restored_state = resume_workflow(
        thread_id,
        {"decision": "RESTORE_OFFICIAL_FACTS"},
    )
    if restored_state["final_status"] != "PENDING_APPROVAL":
        raise RuntimeError(
            "Scenario B Writer restoration did not return to approval: "
            f"{restored_state['final_status']}"
        )
    approved_state = resume_workflow(thread_id, {"decision": "APPROVE"})
    return {
        "thread_id": thread_id,
        "passing_state": passing_state,
        "failed_edit_state": failed_edit_state,
        "restored_state": restored_state,
        "approved_state": approved_state,
    }


def _print_revisions(state: dict[str, Any]) -> None:
    for entry in state["revision_history"]:
        detail = ", ".join(
            f"{item['field']}="
            f"{(item['found'] or '(missing)').replace(chr(0x20B9), 'INR ')}"
            for item in entry["discrepancies"]
        )
        print(
            f"  Revision {entry['revision_number']} ({entry['source']}): "
            f"{entry['verdict']}"
            + (f" - {detail}" if detail else "")
        )


def main() -> int:
    healthy, health_message = asyncio.run(health_check())
    if not healthy:
        print(health_message, file=sys.stderr)
        return 1

    record_hash_before = hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest()
    print("Scenario A: conflicting venue and entry fee")
    try:
        scenario_a = run_scenario_a()
        _print_revisions(scenario_a["approved_state"])
        print(f"  Coordinator decision: {scenario_a['approved_state']['final_status']}")

        print("Scenario B: coordinator edits venue, Writer restores official facts")
        scenario_b = run_scenario_b()
        _print_revisions(scenario_b["approved_state"])
        print(f"  Coordinator decision: {scenario_b['approved_state']['final_status']}")
    except Exception as exc:
        print(f"Demo failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    record_hash_after = hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest()
    if record_hash_before != record_hash_after:
        print("Official record integrity check failed after the demo.", file=sys.stderr)
        return 1
    print(f"Official record SHA-256 unchanged: {record_hash_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
