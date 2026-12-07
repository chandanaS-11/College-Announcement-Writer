"""LangGraph nodes and record-integrity guards."""

from __future__ import annotations

import difflib
import functools
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from langgraph.types import Command, interrupt

from a2a_server.a2a_client import verify_over_a2a
from agents.writer_agent import draft_announcement
from checker.normalizer import expected_facts
import config
from schemas import (
    ANNOUNCEMENT_TONES,
    EventRecord,
    FactCheckReport,
    RevisionEntry,
    canonical_record_hash,
    load_event_record,
)
from workflow.record_store import (
    commit_approved_record,
    get_current_approved_record,
    get_original_record,
)
from workflow.state import WorkflowState


class RecordIntegrityError(RuntimeError):
    """Raised when the official record or its state representation changes."""


def assert_record_integrity(state: dict[str, Any]) -> None:
    record_hash = state.get("record_hash")
    original_record_hash = state.get("original_record_hash")
    if not record_hash and not original_record_hash:
        return
    try:
        file_record, current_file_hash = load_event_record(config.EVENT_RECORD_PATH)
        state_record = EventRecord.model_validate(state.get("record"))
    except Exception as exc:
        raise RecordIntegrityError(f"Official record integrity check failed: {exc}") from exc

    if original_record_hash and current_file_hash != original_record_hash:
        raise RecordIntegrityError(
            "Original event record SHA-256 changed during the workflow; aborting."
        )
    if not record_hash:
        return

    if record_hash == current_file_hash:
        if state_record != file_record:
            raise RecordIntegrityError(
                "Workflow record state differs from the official event record; aborting."
            )
    elif canonical_record_hash(state_record) != record_hash:
        if original_record_hash:
            raise RecordIntegrityError(
                "Workflow record state differs from the target event record; aborting."
            )
        raise RecordIntegrityError(
            "Official event record SHA-256 changed during the workflow; aborting."
        )


def _merge_node_result(
    state: dict[str, Any], result: dict[str, Any] | Command
) -> dict[str, Any]:
    merged = dict(state)
    if isinstance(result, Command):
        if isinstance(result.update, dict):
            merged.update(result.update)
    elif isinstance(result, dict):
        merged.update(result)
    return merged


def integrity_guard(
    node: Callable[[WorkflowState], dict[str, Any] | Command],
) -> Callable[[WorkflowState], dict[str, Any] | Command]:
    """Check integrity both before and after each node, including interrupt resumes."""

    @functools.wraps(node)
    def guarded(state: WorkflowState) -> dict[str, Any] | Command:
        assert_record_integrity(state)
        result = node(state)
        assert_record_integrity(_merge_node_result(state, result))
        return result

    return guarded


@integrity_guard
def load_record_node(state: WorkflowState) -> dict[str, Any]:
    original_record, original_hash = get_original_record()
    current_approved = get_current_approved_record()
    candidate = state.get("candidate_record")
    working_record = (
        EventRecord.model_validate(candidate)
        if candidate is not None
        else current_approved.record
    )
    expected_facts(working_record)
    record_hash = (
        original_hash
        if working_record == original_record
        else canonical_record_hash(working_record)
    )
    return {
        "original_record": original_record.model_dump(mode="json"),
        "original_record_hash": original_hash,
        "base_approved_revision": current_approved.revision_number,
        "record": working_record.model_dump(mode="json"),
        "record_hash": record_hash,
        "revision_history": [],
        "auto_revisions": 0,
        "final_status": "DRAFTING",
    }


@integrity_guard
def writer_node(state: WorkflowState) -> dict[str, Any]:
    record = EventRecord.model_validate(state["record"])
    seed = state.get("initial_draft")
    draft = (
        seed.strip()
        if seed and seed.strip()
        else draft_announcement(record, tone=state.get("tone", "Professional"))
    )
    return {
        "current_draft": draft,
        "pending_source": "Writer",
        "final_status": "CHECKING",
    }


@integrity_guard
def writer_revise_node(state: WorkflowState) -> dict[str, Any]:
    record = EventRecord.model_validate(state["record"])
    current_count = state.get("auto_revisions", 0)
    if current_count >= config.MAX_AUTO_REVISIONS:
        return {
            "final_status": "UNRESOLVED_DISCREPANCIES",
            "next_route": "STOP",
        }
    report = FactCheckReport.model_validate(state["latest_report"])
    discrepancy_data = [item.model_dump() for item in report.discrepancies]
    discrepancy_data.extend(
        {
            "field": "unsupported_claim",
            "expected": "No unsupported factual claims",
            "found": claim,
            "type": "unsupported",
        }
        for claim in report.unsupported_claims
    )
    revised = draft_announcement(
        record,
        tone=state.get("tone", "Professional"),
        previous_draft=state["current_draft"],
        discrepancies=discrepancy_data,
    )
    return {
        "current_draft": revised,
        "pending_source": "Writer",
        "auto_revisions": current_count + 1,
        "final_status": "CHECKING",
    }


@integrity_guard
def a2a_fact_check_node(state: WorkflowState) -> dict[str, Any]:
    record = EventRecord.model_validate(state["record"])
    request_id = str(uuid.uuid4())
    report = verify_over_a2a(
        record,
        state["current_draft"],
        request_id=request_id,
    )
    history = list(state.get("revision_history", []))
    entry = RevisionEntry(
        revision_number=len(history) + 1,
        draft_text=state["current_draft"],
        source=state.get("pending_source", "Writer"),
        verdict=report.verdict,
        discrepancies=report.discrepancies,
        timestamp=datetime.now(timezone.utc).isoformat(),
        a2a_request_id=report.request_id,
    )
    history.append(entry.model_dump(mode="json"))
    return {
        "latest_report": report.model_dump(mode="json"),
        "revision_history": history,
        "final_status": "CHECKED",
    }


@integrity_guard
def check_verdict_node(state: WorkflowState) -> dict[str, Any]:
    report = FactCheckReport.model_validate(state["latest_report"])
    if report.verdict == "PASS":
        return {
            "final_status": "PENDING_APPROVAL",
            "next_route": "APPROVAL",
        }
    if state.get("pending_source") == "Coordinator":
        return {
            "final_status": "NEEDS_REVIEW",
            "next_route": "APPROVAL",
        }
    if state.get("auto_revisions", 0) < config.MAX_AUTO_REVISIONS:
        return {
            "final_status": "REVISING",
            "next_route": "REVISE",
        }
    return {
        "final_status": "UNRESOLVED_DISCREPANCIES",
        "next_route": "STOP",
    }


@integrity_guard
def coordinator_approval_node(state: WorkflowState) -> dict[str, Any]:
    report = FactCheckReport.model_validate(state["latest_report"])
    decision = interrupt(
        {
            "status": state.get("final_status"),
            "verdict": report.verdict,
            "draft": state["current_draft"],
            "revision_number": len(state.get("revision_history", [])),
            "discrepancies": [item.model_dump() for item in report.discrepancies],
            "unsupported_claims": report.unsupported_claims,
            "actions": (
                ["APPROVE", "REJECT", "REQUEST_EDITS", "REGENERATE"]
                if report.verdict == "PASS"
                else ["RESTORE_OFFICIAL_FACTS", "REGENERATE", "REJECT"]
            ),
        }
    )
    if not isinstance(decision, dict):
        raise ValueError("Coordinator response must be an action object.")

    action = str(decision.get("decision", "")).upper()
    if action == "APPROVE":
        assert_approval_allowed(state)
        return {"final_status": "APPROVING", "next_route": "FINALIZE"}
    if action == "REJECT":
        return {"final_status": "REJECTED", "next_route": "FINALIZE"}
    if action == "REQUEST_EDITS":
        edit_text = decision.get("edit_text")
        if not isinstance(edit_text, str) or not edit_text.strip():
            raise ValueError("Coordinator edits must contain non-empty announcement text.")
        return {
            "current_draft": edit_text.strip(),
            "pending_source": "Coordinator",
            "auto_revisions": 0,
            "final_status": "CHECKING",
            "next_route": "CHECK",
        }
    if action == "REGENERATE":
        edit_text = decision.get("edit_text", state["current_draft"])
        if not isinstance(edit_text, str) or not edit_text.strip():
            raise ValueError("Regeneration requires non-empty announcement text.")
        requested_tone = decision.get("tone", state.get("tone", "Professional"))
        if requested_tone not in ANNOUNCEMENT_TONES:
            raise ValueError(f"Unsupported announcement tone: {requested_tone!r}")
        return {
            "current_draft": edit_text.strip(),
            "tone": requested_tone,
            "auto_revisions": 0,
            "final_status": "REVISING",
            "next_route": "REGENERATE",
        }
    if action == "RESTORE_OFFICIAL_FACTS":
        if report.verdict != "FAIL" or state.get("pending_source") != "Coordinator":
            raise ValueError(
                "Restore official facts is available only after a failed coordinator edit."
            )
        return {
            "final_status": "REVISING",
            "next_route": "RESTORE",
        }
    raise ValueError(f"Unsupported coordinator decision: {action!r}")


def assert_approval_allowed(state: dict[str, Any]) -> None:
    """Enforce human-only approval and require a passing, intact latest revision."""
    assert_record_integrity(state)
    report = FactCheckReport.model_validate(state["latest_report"])
    if report.verdict != "PASS":
        raise ValueError("Approval is blocked: the latest revision does not have PASS.")


@integrity_guard
def final_status_node(state: WorkflowState) -> dict[str, Any]:
    assert_record_integrity(state)
    if state.get("final_status") in {"APPROVING", "APPROVED"}:
        assert_approval_allowed(state)
        report = FactCheckReport.model_validate(state["latest_report"])
        approved_record = EventRecord.model_validate(state["record"])
        revision = commit_approved_record(
            approved_record=approved_record,
            approved_announcement=state["current_draft"],
            report=report,
            thread_id=state.get("thread_id", ""),
            expected_original_hash=state.get("original_record_hash"),
        )
        return {
            "final_status": "APPROVED",
            "approved_record_revision": revision.revision_number,
            "approval_timestamp": revision.approval_timestamp,
        }
    return {"final_status": state["final_status"]}


def route_after_check(state: WorkflowState) -> str:
    assert_record_integrity(state)
    return state.get("next_route", "STOP")


def route_after_coordinator(state: WorkflowState) -> str:
    assert_record_integrity(state)
    return state.get("next_route", "FINALIZE")


def revision_diff(state: dict[str, Any]) -> str:
    history = state.get("revision_history", [])
    if len(history) < 2:
        return "No previous revision."
    previous = history[-2]["draft_text"].splitlines()
    current = history[-1]["draft_text"].splitlines()
    return "\n".join(
        difflib.unified_diff(
            previous,
            current,
            fromfile=f"revision-{len(history) - 1}",
            tofile=f"revision-{len(history)}",
            lineterm="",
        )
    )
