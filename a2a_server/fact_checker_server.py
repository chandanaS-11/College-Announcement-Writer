"""Standalone A2A server hosting the remote CrewAI Fact Checker."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any

import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard, Message, Part, Role
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Value
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agents.fact_checker_agent import run_fact_check
from config import A2A_HOST, A2A_LOG_PATH, A2A_PORT, A2A_URL
from schemas import EventRecord


def _get_logger() -> logging.Logger:
    logger = logging.getLogger("college_announcement.a2a")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter("%(message)s")
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    A2A_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        A2A_LOG_PATH,
        maxBytes=2_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return logger


def log_event(event: str, **fields: Any) -> None:
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **fields,
    }
    _get_logger().info(json.dumps(payload, ensure_ascii=False))


class FactCheckerExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        started = time.monotonic()
        request_id = str(uuid.uuid4())
        try:
            incoming = context.message
            if incoming is None:
                raise ValueError("A2A request did not contain a message.")
            payload: dict[str, Any] | None = None
            for part in incoming.parts:
                if part.HasField("data"):
                    raw = json_format.MessageToDict(part.data)
                    if isinstance(raw, dict):
                        payload = raw
                        break
            if payload is None:
                raise ValueError("A2A request must include a JSON data part.")
            request_id = str(payload.get("request_id") or request_id)
            log_event("request_received", request_id=request_id)

            record_payload = payload.get("record")
            draft = payload.get("draft")
            if not isinstance(record_payload, dict):
                raise ValueError("A2A request record must be a JSON object.")
            if not isinstance(draft, str) or not draft.strip():
                raise ValueError("A2A request draft must be a non-empty string.")
            record = EventRecord.model_validate(record_payload)
            log_event(
                "record_received",
                request_id=request_id,
                fields=list(record.model_fields),
            )
            log_event("draft_received", request_id=request_id, characters=len(draft))
            log_event("fact_check_started", request_id=request_id)

            report = await asyncio.to_thread(run_fact_check, record, draft, request_id)
            log_event(
                "verdict_returned",
                request_id=request_id,
                verdict=report.verdict,
                discrepancies=len(report.discrepancies),
                unsupported_claims=len(report.unsupported_claims),
            )
            response = Message(
                message_id=str(uuid.uuid4()),
                context_id=context.context_id,
                role=Role.ROLE_AGENT,
            )
            response.parts.add().data.CopyFrom(
                json_format.ParseDict(report.model_dump(mode="json"), Value())
            )
            await event_queue.enqueue_event(response)
        except Exception as exc:
            log_event(
                "request_failed",
                request_id=request_id,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            log_event(
                "duration",
                request_id=request_id,
                seconds=round(time.monotonic() - started, 3),
            )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("Fact-check requests do not support cancellation.")


def build_agent_card() -> AgentCard:
    card_dict = {
        "name": "Official Event Fact Checker",
        "description": (
            "Independently verifies college announcements against an immutable official event record."
        ),
        "supportedInterfaces": [
            {
                "url": f"{A2A_URL}/",
                "protocolBinding": TransportProtocol.JSONRPC.value,
                "protocolVersion": PROTOCOL_VERSION_CURRENT,
            }
        ],
        "version": "1.0.0",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "verify_announcement",
                "name": "Verify Announcement",
                "description": "Compare event facts and detect unsupported factual claims.",
                "tags": ["fact-checking", "college-announcements"],
                "examples": ["Verify this draft against the supplied official record."],
                "inputModes": ["application/json"],
                "outputModes": ["application/json"],
            }
        ],
    }
    return json_format.ParseDict(card_dict, AgentCard())


async def _health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "agent": "Official Event Fact Checker"})


async def _root_info(_: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "agent": "Official Event Fact Checker",
            "message": (
                "This is the standalone A2A Fact Checker server (JSON-RPC accepts POST /). "
                "Open the Streamlit Coordinator UI at http://127.0.0.1:8501."
            ),
            "endpoints": {
                "health": "/health",
                "agent_card": "/.well-known/agent-card.json",
                "jsonrpc": "POST /",
            },
        }
    )


def create_app() -> Starlette:
    card = build_agent_card()
    handler = DefaultRequestHandler(
        agent_executor=FactCheckerExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    routes = [
        Route("/", _root_info, methods=["GET"]),
        Route("/health", _health, methods=["GET"]),
        *create_agent_card_routes(card),
        *create_jsonrpc_routes(handler, rpc_url="/"),
    ]
    return Starlette(routes=routes)


def main() -> None:
    uvicorn.run(create_app(), host=A2A_HOST, port=A2A_PORT, log_level="info")


if __name__ == "__main__":
    main()
