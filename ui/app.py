"""Streamlit coordinator interface for the College Announcement Writer."""

from __future__ import annotations

import asyncio

import streamlit as st

from a2a_server.a2a_client import health_check
from config import A2A_LOG_PATH, EVENT_RECORD_PATH
from schemas import ANNOUNCEMENT_TONES, load_event_record
from workflow.graph import get_graph, resume_workflow, start_workflow, thread_config
from workflow.nodes import revision_diff

st.set_page_config(page_title="College Announcement Writer", page_icon="📣", layout="wide")
st.title("College Announcement Writer")
st.caption("A local Writer, a remote A2A Fact Checker, and your decision as coordinator.")

try:
    official_record, _record_hash = load_event_record(EVENT_RECORD_PATH)
except ValueError as exc:
    st.error(str(exc))
    st.stop()

with st.expander("Official event record (read-only)", expanded=True):
    st.json(official_record.model_dump())
    st.caption("This record is authoritative and is never edited by the workflow.")

try:
    a2a_healthy, health_message = asyncio.run(health_check())
except RuntimeError as exc:
    a2a_healthy, health_message = False, f"A2A health check failed: {exc}"
if a2a_healthy:
    st.success(f"A2A server: {health_message}")
else:
    st.error(f"A2A server: {health_message}")

tone = st.selectbox(
    "Announcement tone",
    ANNOUNCEMENT_TONES,
    index=1,
    help="Tone changes the invitation wording only; event facts always come from the official record.",
)

graph = get_graph()
thread_id = st.session_state.get("thread_id")
state: dict = {}
if thread_id:
    snapshot = graph.get_state(thread_config(thread_id))
    state = snapshot.values

if st.button("Generate announcement", type="primary", disabled=not a2a_healthy):
    try:
        new_thread_id, _ = start_workflow(tone=tone)
        st.session_state["thread_id"] = new_thread_id
        st.rerun()
    except Exception as exc:
        st.error(f"Could not generate and fact-check the announcement: {type(exc).__name__}: {exc}")

if state:
    report = state.get("latest_report", {})
    verdict = report.get("verdict", "PENDING")
    status = state.get("final_status", "PENDING")
    status_colors = {
        "PASS": "🟢",
        "FAIL": "🔴",
        "PENDING_APPROVAL": "🟡",
        "APPROVED": "✅",
        "REJECTED": "⛔",
        "NEEDS_REVIEW": "🔴",
        "UNRESOLVED_DISCREPANCIES": "🔴",
    }

    st.markdown(
        f"**Fact-check:** {status_colors.get(verdict, '⚪')} `{verdict}`  \n"
        f"**Workflow status:** {status_colors.get(status, '⚪')} "
        f"`{status.replace('_', ' ')}`"
    )

    if verdict == "PASS":
        st.subheader("Verified announcement preview")
        st.code(state.get("current_draft", ""), language="markdown")
        st.caption("Use the copy button on the preview to copy it. Nothing is published automatically.")

    if report:
        with st.expander("Fact-check report", expanded=verdict == "FAIL"):
            st.write(report.get("explanation", ""))
            if report.get("discrepancies"):
                st.dataframe(report["discrepancies"], width="stretch")
            if report.get("missing_details"):
                st.write("**Missing details:**", report["missing_details"])
            if report.get("unsupported_claims"):
                st.write("**Unsupported claims:**", report["unsupported_claims"])

    st.subheader("Revision comparison")
    diff_text = revision_diff(state)
    if diff_text == "No previous revision.":
        st.info(diff_text)
    else:
        st.code(diff_text, language="diff")

    st.subheader("Revision history")
    revisions = state.get("revision_history", [])
    if revisions:
        history_rows = [
            {
                "Revision": item["revision_number"],
                "Source": item["source"],
                "Verdict": item["verdict"],
                "Discrepancies": ", ".join(
                    f"{entry['field']}: {entry['found'] or '(missing)'}"
                    for entry in item["discrepancies"]
                ),
                "UTC timestamp": item["timestamp"],
                "A2A request ID": item["a2a_request_id"],
            }
            for item in revisions
        ]
        st.dataframe(history_rows, width="stretch", hide_index=True)
    else:
        st.info("No checked revisions yet.")

    st.subheader("Edit announcement")
    active = status in {"PENDING_APPROVAL", "NEEDS_REVIEW"}
    if status == "NEEDS_REVIEW":
        st.warning(
            "The latest edit failed fact checking. Edit it and submit again, "
            "restore official facts, or reject."
        )
        if st.button("Restore official facts", disabled=not a2a_healthy):
            try:
                resume_workflow(
                    thread_id,
                    {"decision": "RESTORE_OFFICIAL_FACTS"},
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Could not restore official facts: {type(exc).__name__}: {exc}")

    if active:
        with st.form(f"coordinator_decision_{thread_id}_{len(revisions)}"):
            edit_text = st.text_area(
                "Draft editor",
                value=state.get("current_draft", ""),
                height=240,
                help="Edit the wording here. Submitted edits are sent to the A2A Fact Checker.",
            )
            edit_col, regenerate_col = st.columns(2)
            request_edits = edit_col.form_submit_button(
                "Save edits & fact-check",
                disabled=not a2a_healthy,
            )
            regenerate = regenerate_col.form_submit_button(
                "Regenerate with Writer",
                disabled=not a2a_healthy,
            )
            approve_col, reject_col = st.columns(2)
            approve = approve_col.form_submit_button(
                "Approve",
                type="primary",
                disabled=verdict != "PASS" or status != "PENDING_APPROVAL",
            )
            reject = reject_col.form_submit_button("Reject")

        if request_edits:
            if not edit_text.strip():
                st.error("Announcement text cannot be empty.")
            else:
                try:
                    resume_workflow(
                        thread_id,
                        {"decision": "REQUEST_EDITS", "edit_text": edit_text},
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not submit the edited announcement: {type(exc).__name__}: {exc}")
        elif regenerate:
            if not edit_text.strip():
                st.error("Announcement text cannot be empty.")
            else:
                try:
                    resume_workflow(
                        thread_id,
                        {"decision": "REGENERATE", "edit_text": edit_text},
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not regenerate the announcement: {type(exc).__name__}: {exc}")
        elif approve or reject:
            try:
                resume_workflow(
                    thread_id,
                    {"decision": "APPROVE" if approve else "REJECT"},
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Coordinator decision failed: {type(exc).__name__}: {exc}")
    else:
        st.info(f"This workflow is {status.lower().replace('_', ' ')}.")

    with st.expander("A2A server log"):
        if A2A_LOG_PATH.exists():
            try:
                lines = A2A_LOG_PATH.read_text(encoding="utf-8").splitlines()[-100:]
                st.code("\n".join(lines) if lines else "No A2A events recorded yet.")
            except OSError as exc:
                st.error(f"Could not read the A2A log at {A2A_LOG_PATH}: {exc}")
        else:
            st.info("No A2A log exists yet. It will appear after the first fact-check request.")

    with st.expander("Workflow details"):
        st.write("**Thread ID:**", thread_id)
        st.write("**Record SHA-256:**", state.get("record_hash"))
        st.write("**Tone:**", state.get("tone", "Professional"))
        st.write("**Automatic writer revisions:**", state.get("auto_revisions", 0))
else:
    st.info("Choose a tone and generate an announcement. It will be checked before approval.")

st.caption("Nothing is posted, emailed, or published by this application.")
