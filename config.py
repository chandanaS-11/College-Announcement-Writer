"""Project paths and settings loaded from the local .env file."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

# Disable framework telemetry to keep all network traffic on localhost.
os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(
            f"Missing {name}. Copy .env.example to .env and set the project configuration."
        )
    return value


def _project_path(name: str) -> Path:
    raw_path = Path(_required(name))
    return raw_path if raw_path.is_absolute() else PROJECT_ROOT / raw_path


OLLAMA_BASE_URL = _required("OLLAMA_BASE_URL").rstrip("/")
OLLAMA_MODEL = _required("OLLAMA_MODEL")
A2A_HOST = _required("A2A_HOST")
A2A_PORT = int(_required("A2A_PORT"))
A2A_URL = _required("A2A_URL").rstrip("/")
A2A_TIMEOUT_SECONDS = float(_required("A2A_TIMEOUT_SECONDS"))
A2A_RETRY_ATTEMPTS = int(_required("A2A_RETRY_ATTEMPTS"))
OLLAMA_TIMEOUT_SECONDS = float(_required("OLLAMA_TIMEOUT_SECONDS"))
MAX_AUTO_REVISIONS = int(_required("MAX_AUTO_REVISIONS"))
if not 1 <= A2A_PORT <= 65535:
    raise ValueError("A2A_PORT must be a valid TCP port.")
if A2A_TIMEOUT_SECONDS <= 0 or OLLAMA_TIMEOUT_SECONDS <= 0:
    raise ValueError("Configured network timeouts must be positive.")
if A2A_RETRY_ATTEMPTS < 1:
    raise ValueError("A2A_RETRY_ATTEMPTS must be at least 1.")
if not 0 <= MAX_AUTO_REVISIONS <= 3:
    raise ValueError("MAX_AUTO_REVISIONS must be between 0 and 3.")

EVENT_RECORD_PATH = _project_path("EVENT_RECORD_PATH")
WORKFLOW_DB_PATH = _project_path("WORKFLOW_DB_PATH")
A2A_LOG_PATH = _project_path("A2A_LOG_PATH")
