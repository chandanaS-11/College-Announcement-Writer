from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from config import A2A_URL, OLLAMA_BASE_URL, OLLAMA_MODEL


@pytest.fixture(scope="session")
def integration_services() -> None:
    """Skip live tests with a specific explanation when a required service is down."""
    model_name = OLLAMA_MODEL.split("/", 1)[-1]
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE_URL}/api/tags", timeout=3) as response:
            tags = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        pytest.skip(f"Live integration requires Ollama at {OLLAMA_BASE_URL}: {exc}")

    installed = {model.get("name") for model in tags.get("models", [])}
    if model_name not in installed:
        pytest.skip(
            f"Live integration requires the pulled Ollama model {model_name!r}."
        )

    try:
        with urllib.request.urlopen(f"{A2A_URL}/health", timeout=3) as response:
            health = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        pytest.skip(f"Live integration requires the A2A server at {A2A_URL}: {exc}")
    if health.get("status") != "ok":
        pytest.skip(f"A2A server at {A2A_URL} is not healthy.")
