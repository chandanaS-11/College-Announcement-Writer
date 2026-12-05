"""LangGraph state persisted by the SQLite checkpointer."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from schemas import AnnouncementTone


class WorkflowState(TypedDict, total=False):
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
