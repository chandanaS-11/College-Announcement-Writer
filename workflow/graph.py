"""Checkpointed LangGraph announcement workflow."""

from __future__ import annotations

import sqlite3
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from checker.normalizer import expected_facts
import config
from schemas import AnnouncementTone, EventRecord
from workflow.nodes import (
    a2a_fact_check_node,
    check_verdict_node,
    coordinator_approval_node,
    final_status_node,
    load_record_node,
    route_after_check,
    route_after_coordinator,
    writer_node,
    writer_revise_node,
)
from workflow.record_store import init_record_store
from workflow.state import WorkflowState


@lru_cache(maxsize=8)
def _compiled_graph_for_db(db_path_str: str) -> Any:
    """Build the graph once per DB path and keep its SQLite checkpointer open."""
    db_path = Path(db_path_str)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    init_record_store(db_path)
    connection = sqlite3.connect(db_path, check_same_thread=False)
    checkpointer = SqliteSaver(connection)
    checkpointer.setup()

    builder = StateGraph(WorkflowState)
    builder.add_node("load_record", load_record_node)
    builder.add_node("writer", writer_node)
    builder.add_node("writer_revise", writer_revise_node)
    builder.add_node("a2a_fact_check", a2a_fact_check_node)
    builder.add_node("check_verdict", check_verdict_node)
    builder.add_node("coordinator_approval", coordinator_approval_node)
    builder.add_node("final_status", final_status_node)

    builder.add_edge(START, "load_record")
    builder.add_edge("load_record", "writer")
    builder.add_edge("writer", "a2a_fact_check")
    builder.add_edge("writer_revise", "a2a_fact_check")
    builder.add_edge("a2a_fact_check", "check_verdict")
    builder.add_conditional_edges(
        "check_verdict",
        route_after_check,
        {
            "APPROVAL": "coordinator_approval",
            "REVISE": "writer_revise",
            "STOP": "final_status",
        },
    )
    builder.add_conditional_edges(
        "coordinator_approval",
        route_after_coordinator,
        {
            "FINALIZE": "final_status",
            "CHECK": "a2a_fact_check",
            "RESTORE": "writer_revise",
            "REGENERATE": "writer_revise",
        },
    )
    builder.add_edge("final_status", END)
    return builder.compile(checkpointer=checkpointer)


def get_graph(db_path: Path | None = None) -> Any:
    resolved = (db_path if db_path is not None else config.WORKFLOW_DB_PATH).resolve()
    return _compiled_graph_for_db(str(resolved))


def reset_graph_cache() -> None:
    _compiled_graph_for_db.cache_clear()


def thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


def start_workflow(
    *,
    initial_draft: str | None = None,
    tone: AnnouncementTone = "Professional",
    thread_id: str | None = None,
    candidate_record: EventRecord | dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    thread_id = thread_id or str(uuid.uuid4())
    candidate_payload: dict[str, str] | None = None
    if candidate_record is not None:
        validated = EventRecord.model_validate(candidate_record)
        expected_facts(validated)
        candidate_payload = validated.model_dump(mode="json")

    run_config = thread_config(thread_id)
    graph = get_graph()
    graph.invoke(
        {
            "thread_id": thread_id,
            "initial_draft": initial_draft,
            "tone": tone,
            "candidate_record": candidate_payload,
        },
        config=run_config,
    )
    return thread_id, graph.get_state(run_config).values


def resume_workflow(thread_id: str, decision: dict[str, Any]) -> dict[str, Any]:
    graph = get_graph()
    run_config = thread_config(thread_id)
    graph.invoke(Command(resume=decision), config=run_config)
    return graph.get_state(run_config).values


def list_recent_threads(limit: int = 15, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return recent checkpointed workflow threads ordered by latest activity."""
    resolved = db_path if db_path is not None else config.WORKFLOW_DB_PATH
    graph = get_graph(resolved)
    if not resolved.exists():
        return []
    with sqlite3.connect(resolved) as connection:
        rows = connection.execute(
            "SELECT thread_id FROM checkpoints GROUP BY thread_id "
            "ORDER BY MAX(rowid) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    summaries: list[dict[str, Any]] = []
    for (thread_id,) in rows:
        values = graph.get_state(thread_config(thread_id)).values or {}
        if not values:
            continue
        summaries.append(
            {
                "thread_id": thread_id,
                "final_status": values.get("final_status", "PENDING"),
                "verdict": values.get("latest_report", {}).get("verdict", "PENDING"),
                "tone": values.get("tone", "Professional"),
                "revisions": len(values.get("revision_history", [])),
            }
        )
    return summaries
