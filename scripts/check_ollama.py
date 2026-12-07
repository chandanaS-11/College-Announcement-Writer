"""Check local Ollama connectivity and run a minimal qwen inference."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

from config import OLLAMA_BASE_URL, OLLAMA_MODEL, OLLAMA_TIMEOUT_SECONDS


def check_ollama_ready(timeout: float | None = None) -> tuple[bool, str]:
    """Check whether Ollama is reachable and the configured model is pulled."""
    model_name = OLLAMA_MODEL.split("/", 1)[-1]
    effective_timeout = timeout if timeout is not None else min(OLLAMA_TIMEOUT_SECONDS, 10)
    try:
        with urllib.request.urlopen(
            f"{OLLAMA_BASE_URL}/api/tags",
            timeout=effective_timeout,
        ) as response:
            tags = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        return (
            False,
            f"Ollama is not responding at {OLLAMA_BASE_URL}: {exc}. "
            "Start Ollama, then run `ollama pull qwen2.5:3b`.",
        )

    installed = {model.get("name") for model in tags.get("models", [])}
    if model_name not in installed:
        return (
            False,
            f"Model {model_name!r} is not pulled in Ollama at {OLLAMA_BASE_URL}. "
            "Run `ollama pull qwen2.5:3b` and try again.",
        )
    return True, f"Ollama ready at {OLLAMA_BASE_URL} ({model_name})"


def main() -> int:
    model_name = OLLAMA_MODEL.split("/", 1)[-1]
    ready, message = check_ollama_ready()
    if not ready:
        print(message, file=sys.stderr)
        return 1

    payload = json.dumps(
        {
            "model": model_name,
            "messages": [{"role": "user", "content": "Reply with exactly: Ollama ready"}],
            "stream": False,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{OLLAMA_BASE_URL}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT_SECONDS) as response:
            result = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"Ollama inference failed for {model_name}: {exc}", file=sys.stderr)
        return 1

    answer = result.get("message", {}).get("content", "").strip()
    if not answer:
        print("Ollama returned an empty response.", file=sys.stderr)
        return 1
    print(f"Ollama: connected to {OLLAMA_BASE_URL}")
    print(f"Model: {model_name}")
    print(f"Test response: {answer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
