"""A2A SDK client used by the LangGraph workflow."""

from __future__ import annotations

import asyncio
import random
import uuid
from typing import Any

import httpx
from a2a.client import A2ACardResolver, ClientCallContext, ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError
from a2a.types import Message, Part, Role, SendMessageRequest
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Value

from config import A2A_RETRY_ATTEMPTS, A2A_TIMEOUT_SECONDS, A2A_URL
from schemas import EventRecord, FactCheckReport


class A2AServerUnavailableError(RuntimeError):
    """The configured remote fact-checker could not be reached."""


class A2AResponseError(RuntimeError):
    """The remote A2A response did not contain a valid fact-check report."""


async def _check_health(http: httpx.AsyncClient) -> None:
    response = await http.get(f"{A2A_URL}/health")
    response.raise_for_status()
    if response.json().get("status") != "ok":
        raise A2AResponseError("A2A health endpoint returned an unexpected response.")


def _report_from_stream(events: list[Any], request_id: str) -> FactCheckReport:
    for event in reversed(events):
        if event.HasField("message"):
            for part in event.message.parts:
                if part.HasField("data"):
                    payload = json_format.MessageToDict(part.data)
                    try:
                        report = FactCheckReport.model_validate(payload)
                    except Exception as exc:
                        raise A2AResponseError(
                            f"A2A fact-check response failed schema validation: {exc}"
                        ) from exc
                    if report.request_id != request_id:
                        raise A2AResponseError(
                            "A2A response request_id did not match the submitted request."
                        )
                    return report
    raise A2AResponseError("A2A response did not include a JSON fact-check report.")


async def _send_once(
    record: EventRecord,
    draft: str,
    request_id: str,
) -> FactCheckReport:
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(A2A_TIMEOUT_SECONDS)
    ) as http:
        await _check_health(http)
        card = await A2ACardResolver(http, A2A_URL).get_agent_card()
        client = ClientFactory(
            ClientConfig(streaming=False, httpx_client=http)
        ).create(card)

        message = Message(
            message_id=str(uuid.uuid4()),
            role=Role.ROLE_USER,
        )
        data_part = Part()
        payload = {
            "request_id": request_id,
            "record": record.model_dump(mode="json"),
            "draft": draft,
        }
        data_part.data.CopyFrom(json_format.ParseDict(payload, Value()))
        message.parts.add().CopyFrom(data_part)
        request = SendMessageRequest(message=message)
        events: list[Any] = []
        async with client:
            async for event in client.send_message(
                request,
                context=ClientCallContext(timeout=A2A_TIMEOUT_SECONDS),
            ):
                events.append(event)
        return _report_from_stream(events, request_id)


async def _verify_async(
    record: EventRecord,
    draft: str,
    request_id: str,
) -> FactCheckReport:
    last_error: Exception | None = None
    for attempt in range(A2A_RETRY_ATTEMPTS):
        try:
            return await _send_once(record, draft, request_id)
        except A2AResponseError:
            raise
        except (A2AClientError, httpx.HTTPError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt + 1 < A2A_RETRY_ATTEMPTS:
            await asyncio.sleep(min(0.5 * (2**attempt) + random.random() * 0.1, 4))

    raise A2AServerUnavailableError(
        f"A2A server unavailable at {A2A_URL}: {last_error}"
    ) from last_error


def verify_over_a2a(
    record: EventRecord,
    draft: str,
    *,
    request_id: str | None = None,
) -> FactCheckReport:
    """Health-check, resolve the Agent Card, and send a JSON data part via A2A."""
    return asyncio.run(
        _verify_async(record, draft, request_id or str(uuid.uuid4()))
    )


async def health_check() -> tuple[bool, str]:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(min(A2A_TIMEOUT_SECONDS, 5.0))
        ) as http:
            await _check_health(http)
            return True, f"A2A server healthy at {A2A_URL}"
    except (httpx.HTTPError, OSError) as exc:
        return False, f"A2A server unavailable at {A2A_URL}: {exc}"
