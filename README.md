# College Announcement Writer

A beginner-friendly, local-first multi-agent application for drafting and
verifying college announcements. A human coordinator—not either agent—makes
the final approval or rejection decision.

## The problem

Announcements can sound polished and still contain incorrect dates, times,
venues, or fees. This application keeps the official event record authoritative:
the Writer can improve invitation wording, but the application renders factual
fields from the frozen record and never edits that record to match a draft.

## Architecture

```mermaid
flowchart LR
    UI[Streamlit coordinator] -->|start / resume, thread_id| LG[LangGraph workflow]
    LG --> W[CrewAI Writer]
    W -->|wording only| LG
    LG -->|A2A JSON data: record + draft| A2A[Separate A2A Fact Checker process]
    A2A --> D[Deterministic fact comparison]
    A2A --> F[CrewAI semantic review]
    D --> R[Combined fact-check report]
    F --> R
    R -->|PASS / FAIL| LG
    LG -->|interrupt: human decision| UI
    LG --> CP[(SQLite checkpoint)]
    W --> O[Ollama: qwen2.5:3b]
    F --> O
```

All model inference uses the local Ollama server. CrewAI/OpenTelemetry
telemetry and Streamlit usage statistics are disabled. The A2A service and
Streamlit bind to `127.0.0.1` by default.

## Agent roles and verification

- **Writer (local CrewAI agent):** gets the official record and, for revisions,
  the prior draft and discrepancy list. The model supplies invitation wording
  only; event facts are rendered directly from the immutable record.
- **Fact Checker (separate CrewAI process over A2A):** receives a JSON data part
  containing the record and draft. A deterministic layer extracts and compares
  required facts; a local LLM checks for unsupported claims such as invented
  speakers, prizes, certificates, or food. The model cannot override a
  deterministic mismatch. Invalid semantic-review JSON is retried and then
  produces a structured `FAIL`.
- **Coordinator (human in Streamlit):** can approve, reject, or request edits.
  Edits are saved as new revisions and checked again. A failed coordinator edit
  can be handed back to the Writer with **Restore official facts**.

The official record is `data/event_record.json`, validated by a frozen Pydantic
model. Its SHA-256 hash is stored in workflow state and checked around workflow
nodes and before finalization. Approval is guarded in code and requires an
intact record and a passing latest revision.

## A2A flow

Run `python -m a2a_server.fact_checker_server` as its own process. It publishes
an Agent Card at `/.well-known/agent-card.json` with the
`verify_announcement` skill, accepts JSON-RPC A2A requests at the advertised
endpoint, and reports live events to stdout and `logs/a2a_server.jsonl`.

The workflow uses the official `a2a-sdk` client to check health, resolve the
Agent Card, send the record and draft as a JSON data part, and validate the
response. Requests have a timeout and bounded retries with backoff; if the
service is unavailable, the client reports `A2A server unavailable at <url>`.

## Workflow and approval

```mermaid
flowchart TD
    A[Load and hash official record] --> B[Writer drafts]
    B --> C[A2A fact check]
    C --> D{Verdict}
    D -->|FAIL, fewer than 3 auto revisions| E[Writer revises]
    E --> C
    D -->|FAIL, revision cap reached| X[Unresolved discrepancies]
    D -->|PASS| H[Interrupt for coordinator]
    H -->|APPROVE, guarded by PASS and hash| P[APPROVED]
    H -->|REJECT| N[REJECTED]
    H -->|REQUEST_EDITS| I[Append coordinator revision]
    I --> C
    I -->|FAIL and restore requested| E
```

LangGraph checkpoints workflow state in SQLite. Streamlit keeps the workflow
`thread_id` in its session so it can resume at the coordinator interrupt.
Automatic Writer revisions are capped at three per verification cycle;
coordinator edits do not consume that budget and begin a new cycle. Every
revision is appended to history with its source, verdict, discrepancies,
timestamp, and A2A request ID. No announcement is posted, emailed, or published.

## Tech stack

- Python 3.11+ (validated here with Python 3.12)
- Ollama and `qwen2.5:3b`
- CrewAI, LangGraph, LangGraph SQLite checkpointer
- Official `a2a-sdk` with HTTP server support
- Streamlit, Pydantic v2, pytest

Exact dependency versions are pinned in `requirements.txt`.

## Project structure

```text
agents/
  writer_agent.py
  fact_checker_agent.py
a2a_server/
  fact_checker_server.py
  a2a_client.py
checker/
  normalizer.py
  comparator.py
workflow/
  graph.py
  nodes.py
  state.py
ui/
  app.py
data/
  event_record.json
scripts/
  check_ollama.py
  run_demo.py
tests/
  test_normalizer.py
  test_fact_checker.py
  test_workflow.py
  test_conflict_scenario.py
  test_a2a_integration.py
logs/
  .gitkeep
.streamlit/
  config.toml
.env.example
requirements.txt
README.md
```

## Install

Open PowerShell in the project directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell prevents environment activation, run commands through
`.venv\Scripts\python.exe` instead. Review `.env` for local host, port, timeout,
and file-path settings. Do not commit `.env`; it is ignored by Git.

## Set up Ollama

Install and start Ollama, then pull the configured local model:

```powershell
ollama pull qwen2.5:3b
python -m scripts.check_ollama
```

The check confirms the model is installed and makes a minimal local inference.
It prints a clear error if Ollama is stopped or the model is missing. No API
keys or external inference services are used.

## Run the application

Use separate PowerShell terminals, with the project environment activated in
each.

1. Start the standalone A2A Fact Checker:

   ```powershell
   python -m a2a_server.fact_checker_server
   ```

   The default URL is `http://127.0.0.1:10000`. Check the health endpoint and
   Agent Card in another terminal if desired:

   ```powershell
   Invoke-RestMethod http://127.0.0.1:10000/health
   Invoke-RestMethod http://127.0.0.1:10000/.well-known/agent-card.json
   ```

2. Start the coordinator UI:

   ```powershell
   streamlit run ui/app.py
   ```

3. Open the local URL printed by Streamlit, choose a tone, and select
   **Generate announcement**. The Writer uses the local model; the draft is
   automatically checked by the A2A Fact Checker. Edit the draft and select
   **Save edits & fact-check** to check changes. Review the report and verified
   preview before making the final human decision.

## Tests

Run deterministic and offline tests without local services:

```powershell
pytest -m "not integration" -q
```

Run the complete suite, including tests against the real Ollama model and
running A2A server:

```powershell
pytest -q
```

Integration tests are marked `integration`. They skip with a clear reason if
Ollama, the configured model, or the A2A health endpoint is unavailable.
Unit tests cover normalization, deterministic comparisons, workflow guards,
approval, integrity, and error handling without fabricating LLM results.

## Live conflict demonstration

Run both required end-to-end scenarios against the real local model and A2A
server:

```powershell
python -m scripts.run_demo
```

**Captured output from the final live run:**

```text
Using an approximate input token count for model 'qwen2.5:3b': assuming one token per four characters because a native token count is unavailable.
The context window of model 'qwen2.5:3b' is unknown, so CrewAI assumes 8,192 tokens (6,963 usable). If the model's window is different, pass it as LLM(model=..., context_window_size=<tokens>).
WARNING:crewai.llms.base_llm:Using an approximate input token count for model 'qwen2.5:3b': assuming one token per four characters because a native token count is unavailable.
Scenario A: conflicting venue and entry fee
  Revision 1 (Writer): FAIL - venue=seminar hall 1, entry_fee=INR 100
  Revision 2 (Writer): PASS
  Coordinator decision: APPROVED
Scenario B: coordinator edits venue, Writer restores official facts
  Revision 1 (Writer): PASS
  Revision 2 (Coordinator): FAIL - venue=seminar hall 1
  Revision 3 (Writer): PASS
  Coordinator decision: APPROVED
Official record SHA-256 unchanged: ae4713fdc2df7a29b57e387eebea355e5d4692abfb3d8885a54b0f2712968490
```

The demo exits nonzero if either scenario does not reach the expected human
approval point, if the Writer does not restore the checked facts, or if the
official record hash changes.

## Screenshots

No screenshots are included yet. Add screenshots of the local Streamlit
coordinator page here if you capture them; avoid including personal or
sensitive information.

## Troubleshooting

- **Ollama connection error:** start Ollama and rerun
  `python -m scripts.check_ollama`.
- **Model not found:** run `ollama pull qwen2.5:3b`; confirm `.env` uses
  `ollama/qwen2.5:3b` and the local Ollama URL.
- **A2A server unavailable:** start the Fact Checker in its own terminal and
  confirm `A2A_HOST`, `A2A_PORT`, and `A2A_URL` agree in `.env`. The UI shows
  the health status; the client reports a clear unavailable error.
- **Invalid event record:** check required non-empty fields and JSON syntax in
  `data/event_record.json`. Missing or invalid fields are reported rather than
  replaced with defaults.
- **Semantic review returns invalid JSON:** the local Fact Checker retries
  twice; if all responses remain invalid, it returns a structured `FAIL`.
- **Port already in use:** choose an unused `A2A_PORT` and matching `A2A_URL`
  in `.env`, then restart the A2A process.

## Limitations

- A 3B model can miss nuanced unsupported claims or produce inconsistent
  wording. Deterministic normalization and comparison handle required facts so
  the model cannot turn a field mismatch into `PASS`.
- Semantic checks for claims not present in the official record still depend on
  the local model; review the report as coordinator.
- The fictional event record is intentionally small and uses a fixed set of
  required fields. Extending it requires updating the model, normalizer,
  comparator, and tests together.
- This is a local demonstration app, not an announcement publishing system.
