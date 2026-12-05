"""Checkpointed LangGraph announcement workflow."""

from __future__ import annotations

import sqlite3
import uuid
from functools import lru_cache
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from config import WORKFLOW_DB_PATH
from schemas import AnnouncementTone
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
from workflow.state import WorkflowState


@lru_cache(maxsize=1)
def get_graph() -> Any:
    """Build the graph once and keep its SQLite checkpointer open for UI reruns."""
    WORKFLOW_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(WORKFLOW_DB_PATH, check_same_thread=False)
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


def thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


def start_workflow(
    *,
    initial_draft: str | None = None,
    tone: AnnouncementTone = "Professional",
    thread_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    thread_id = thread_id or str(uuid.uuid4())
    config = thread_config(thread_id)
    graph = get_graph()
    graph.invoke({"initial_draft": initial_draft, "tone": tone}, config=config)
    return thread_id, graph.get_state(config).values


def resume_workflow(thread_id: str, decision: dict[str, Any]) -> dict[str, Any]:
    graph = get_graph()
    config = thread_config(thread_id)
    graph.invoke(Command(resume=decision), config=config)
    return graph.get_state(config).values
