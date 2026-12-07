"""LangGraph state persisted by the SQLite checkpointer."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from schemas import AnnouncementTone


class WorkflowState(TypedDict, total=False):
    thread_id: str
    original_record: dict[str, str]
    original_record_hash: str
    base_approved_revision: int
    candidate_record: dict[str, str] | None
    record: dict[str, str]
    record_hash: str
    initial_draft: str | None
    tone: AnnouncementTone
    current_draft: str
    pending_source: Literal["Writer", "Coordinator"]
    latest_report: dict[str, Any]
    revision_history: list[dict[str, Any]]
    auto_revisions: int
    final_status: str
    next_route: str
    approved_record_revision: int | None
    approval_timestamp: str | None
