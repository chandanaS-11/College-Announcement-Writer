"""Streamlit coordinator interface for the College Announcement Writer."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st

from a2a_server.a2a_client import health_check
from checker.normalizer import expected_facts, extract_candidate_record_from_draft
from config import A2A_LOG_PATH
from schemas import ANNOUNCEMENT_TONES, EventRecord
from scripts.check_ollama import check_ollama_ready
from workflow.graph import (
    get_graph,
    list_recent_threads,
    resume_workflow,
    start_workflow,
    thread_config,
)
from workflow.nodes import revision_diff
from workflow.record_store import (
    get_approved_record_history,
    get_current_approved_record,
    get_original_record,
)

st.set_page_config(page_title="College Announcement Writer", page_icon="📣", layout="wide")
st.title("College Announcement Writer")
st.caption("A local Writer, a remote A2A Fact Checker, and your decision as coordinator.")

try:
    original_record, original_record_hash = get_original_record()
    current_approved = get_current_approved_record()
    approved_history = get_approved_record_history()
except ValueError as exc:
    st.error(str(exc))
    st.stop()

st.subheader("Event Records")
orig_col, curr_col = st.columns(2)
with orig_col:
    with st.container(border=True):
        st.markdown("### Original Event Record (Immutable Source)")
        st.caption(
            "Loaded from `data/event_record.json`. Preserved untouched as the original baseline."
        )
        st.json(original_record.model_dump())

with curr_col:
    with st.container(border=True):
        st.markdown("### Current Approved Event Record (Active Source)")
        if current_approved.revision_number == 0:
            st.caption(
                "Revision `0` (initialized from Original Event Record; no coordinator approvals yet)."
            )
        else:
            st.caption(
                f"Revision `{current_approved.revision_number}` · Approved at "
                f"`{current_approved.updated_at}`"
            )
        st.json(current_approved.record.model_dump())

with st.expander(
    f"Approved Record Revision History ({len(approved_history)})",
    expanded=False,
):
    if approved_history:
        for item in reversed(approved_history):
            st.markdown(
                f"**Revision {item.revision_number}** · Approved `{item.approval_timestamp}` · "
                f"Thread `{item.thread_id}` · A2A `{item.a2a_request_id}`"
            )
            prev_col, next_col = st.columns(2)
            with prev_col:
                st.caption("Previous record")
                st.json(item.previous_record.model_dump())
            with next_col:
                st.caption("Approved record")
                st.json(item.approved_record.model_dump())
            st.caption("Approved announcement")
            st.code(item.approved_announcement, language="markdown")
            st.divider()
    else:
        st.info(
            "No approved record revisions yet. Approving a passing announcement will "
            "update the Current Approved Event Record and record history here."
        )

try:
    a2a_healthy, health_message = asyncio.run(health_check())
except RuntimeError as exc:
    a2a_healthy, health_message = False, f"A2A health check failed: {exc}"
ollama_healthy, ollama_message = check_ollama_ready(timeout=2.0)
services_ready = a2a_healthy and ollama_healthy

a2a_col, ollama_col = st.columns(2)
with a2a_col:
    if a2a_healthy:
        st.success(f"A2A server: {health_message}")
    else:
        st.error(f"A2A server: {health_message}")
with ollama_col:
    if ollama_healthy:
        st.success(f"Ollama: {ollama_message}")
    else:
        st.error(f"Ollama: {ollama_message}")

with st.sidebar:
    st.subheader("Workflow sessions")
    if st.button("New announcement", use_container_width=True):
        st.session_state.pop("thread_id", None)
        st.rerun()
    recent_threads = list_recent_threads(limit=15)
    if recent_threads:
        thread_labels = {
            item["thread_id"]: (
                f"{item['thread_id'][:12]}... · {item['final_status']} "
                f"({item['revisions']} rev)"
            )
            for item in recent_threads
        }
        selected_thread = st.selectbox(
            "Recent checkpointed threads",
            options=[item["thread_id"] for item in recent_threads],
            format_func=lambda tid: thread_labels[tid],
        )
        if st.button("Load selected thread", use_container_width=True):
            st.session_state["thread_id"] = selected_thread
            st.rerun()
    else:
        st.caption("No saved threads yet.")

graph = get_graph()
thread_id = st.session_state.get("thread_id")
state: dict = {}
if thread_id:
    snapshot = graph.get_state(thread_config(thread_id))
    state = snapshot.values

st.divider()
st.subheader("Draft Announcement")

rev_key = current_approved.revision_number
active_approved = current_approved.record
with st.expander(
    "Event details for new draft (defaults to Current Approved Event Record)",
    expanded=True,
):
    st.caption(
        "Update any field below to propose new event details for this draft. "
        "The Current Approved Event Record is NOT updated until the draft passes "
        "A2A fact-checking and you click Approve."
    )
    field_col1, field_col2 = st.columns(2)
    with field_col1:
        cand_event_name = st.text_input(
            "Event name",
            value=active_approved.event_name,
            key=f"cand_event_name_r{rev_key}",
        )
        cand_date = st.text_input(
            "Date",
            value=active_approved.date,
            key=f"cand_date_r{rev_key}",
        )
        cand_start_time = st.text_input(
            "Start time",
            value=active_approved.start_time,
            key=f"cand_start_time_r{rev_key}",
        )
        cand_end_time = st.text_input(
            "End time",
            value=active_approved.end_time,
            key=f"cand_end_time_r{rev_key}",
        )
    with field_col2:
        cand_venue = st.text_input(
            "Venue",
            value=active_approved.venue,
            key=f"cand_venue_r{rev_key}",
        )
        cand_entry_fee = st.text_input(
            "Entry fee",
            value=active_approved.entry_fee,
            key=f"cand_entry_fee_r{rev_key}",
        )
        cand_deadline = st.text_input(
            "Registration deadline",
            value=active_approved.registration_deadline,
            key=f"cand_deadline_r{rev_key}",
        )

default_tone = state.get("tone", "Professional")
tone_index = (
    ANNOUNCEMENT_TONES.index(default_tone)
    if default_tone in ANNOUNCEMENT_TONES
    else 1
)
tone = st.selectbox(
    "Announcement tone",
    ANNOUNCEMENT_TONES,
    index=tone_index,
    help="Tone changes the invitation wording only; event facts always come from the active target record.",
)

if st.button("Generate announcement", type="primary", disabled=not services_ready):
    try:
        candidate = EventRecord(
            event_name=cand_event_name,
            date=cand_date,
            start_time=cand_start_time,
            end_time=cand_end_time,
            venue=cand_venue,
            entry_fee=cand_entry_fee,
            registration_deadline=cand_deadline,
        )
        expected_facts(candidate)
        with st.spinner("Drafting announcement with local Writer and fact-checking via A2A..."):
            new_thread_id, _ = start_workflow(tone=tone, candidate_record=candidate)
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
    if state.get("approved_record_revision"):
        st.success(
            f"Approved and committed to Current Approved Event Record as Revision "
            f"{state['approved_record_revision']} at {state.get('approval_timestamp')}."
        )
    if state.get("record"):
        with st.expander("Target record checked for this draft", expanded=False):
            st.json(state["record"])
            st.caption(
                f"Started from Current Approved Event Record revision "
                f"`{state.get('base_approved_revision', 0)}`."
            )

    if verdict == "PASS":
        st.subheader("Verified announcement preview")
        st.code(state.get("current_draft", ""), language="markdown")
        st.caption("Use the copy button on the preview to copy it. Nothing is published automatically.")
    elif state.get("current_draft"):
        st.subheader("Latest draft (unverified)")
        st.warning("This draft did not pass fact checking and cannot be approved until issues are resolved.")
        st.code(state.get("current_draft", ""), language="markdown")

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
        if st.button("Restore official facts", disabled=not services_ready):
            try:
                with st.spinner("Restoring official facts with Writer and re-verifying via A2A..."):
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
            edit_col, new_from_edit_col, regenerate_col = st.columns(3)
            request_edits = edit_col.form_submit_button(
                "Save edits & fact-check",
                disabled=not services_ready,
                help="Fact-check your draft edits against this thread's target event record.",
            )
            new_from_edits = new_from_edit_col.form_submit_button(
                "New announcement from edits",
                disabled=not services_ready,
                help="Extract updated event details from your draft edits and start a new draft + A2A fact check.",
            )
            regenerate = regenerate_col.form_submit_button(
                "Regenerate wording",
                disabled=not services_ready,
                help="Ask the Writer for a new invitation sentence using the same target event details.",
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
                    with st.spinner("Sending edited announcement to A2A Fact Checker..."):
                        resume_workflow(
                            thread_id,
                            {"decision": "REQUEST_EDITS", "edit_text": edit_text},
                        )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not submit the edited announcement: {type(exc).__name__}: {exc}")
        elif new_from_edits:
            if not edit_text.strip():
                st.error("Announcement text cannot be empty.")
            else:
                try:
                    fallback_record = (
                        EventRecord.model_validate(state["record"])
                        if state.get("record")
                        else active_approved
                    )
                    candidate = extract_candidate_record_from_draft(
                        edit_text,
                        fallback_record,
                    )
                    with st.spinner(
                        "Creating new announcement from your edits and verifying via A2A..."
                    ):
                        new_thread_id, _ = start_workflow(
                            tone=tone,
                            candidate_record=candidate,
                        )
                    st.session_state["thread_id"] = new_thread_id
                    st.rerun()
                except Exception as exc:
                    st.error(
                        "Could not create a new announcement from your draft edits: "
                        f"{type(exc).__name__}: {exc}"
                    )
        elif regenerate:
            if not edit_text.strip():
                st.error("Announcement text cannot be empty.")
            else:
                try:
                    with st.spinner("Regenerating announcement with Writer and fact-checking via A2A..."):
                        resume_workflow(
                            thread_id,
                            {"decision": "REGENERATE", "edit_text": edit_text, "tone": tone},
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
        st.write("**Original record SHA-256:**", state.get("original_record_hash", original_record_hash))
        st.write("**Target record SHA-256:**", state.get("record_hash"))
        st.write("**Base approved revision:**", state.get("base_approved_revision", 0))
        st.write("**Tone:**", state.get("tone", "Professional"))
        st.write("**Automatic writer revisions:**", state.get("auto_revisions", 0))
else:
    st.info("Choose a tone and generate an announcement. It will be checked before approval.")

st.caption("Nothing is posted, emailed, or published by this application.")
