"""Transactional SQLite store for the Current Approved Event Record and history."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from checker.comparator import compare_draft
from checker.normalizer import expected_facts
import config
from schemas import (
    ApprovedRecordRevision,
    CurrentApprovedRecord,
    EventRecord,
    FactCheckReport,
    canonical_record_hash,
    load_event_record,
)


def _resolve_db_path(db_path: Path | None) -> Path:
    return db_path if db_path is not None else config.WORKFLOW_DB_PATH


def _open_connection(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_record_store(db_path: Path | None = None) -> None:
    """Ensure the approved-record and revision-history tables exist."""
    resolved = _resolve_db_path(db_path)
    with _open_connection(resolved) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS approved_event_record (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                revision_number INTEGER NOT NULL CHECK (revision_number >= 0),
                record_json TEXT NOT NULL,
                record_hash TEXT NOT NULL,
                updated_at TEXT,
                approved_announcement TEXT,
                source_thread_id TEXT,
                a2a_request_id TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS approved_record_history (
                revision_number INTEGER PRIMARY KEY CHECK (revision_number >= 1),
                previous_record_json TEXT NOT NULL,
                approved_record_json TEXT NOT NULL,
                approved_record_hash TEXT NOT NULL,
                approval_timestamp TEXT NOT NULL,
                approved_announcement TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                a2a_request_id TEXT NOT NULL
            )
            """
        )


def get_original_record() -> tuple[EventRecord, str]:
    """Load the immutable baseline EventRecord and its exact file SHA-256."""
    return load_event_record(config.EVENT_RECORD_PATH)


def get_current_approved_record(db_path: Path | None = None) -> CurrentApprovedRecord:
    """Return the latest approved record, falling back to the immutable original."""
    resolved = _resolve_db_path(db_path)
    init_record_store(resolved)
    with _open_connection(resolved) as conn:
        row = conn.execute(
            """
            SELECT revision_number, record_json, record_hash, updated_at,
                   approved_announcement, source_thread_id, a2a_request_id
            FROM approved_event_record
            WHERE id = 1
            """
        ).fetchone()

    if row is None:
        original_record, _ = get_original_record()
        return CurrentApprovedRecord(
            revision_number=0,
            record=original_record,
            record_hash=canonical_record_hash(original_record),
        )

    record = EventRecord.model_validate_json(row[1])
    return CurrentApprovedRecord(
        revision_number=row[0],
        record=record,
        record_hash=row[2],
        updated_at=row[3],
        approved_announcement=row[4],
        source_thread_id=row[5],
        a2a_request_id=row[6],
    )


def get_approved_record_history(
    db_path: Path | None = None,
    *,
    limit: int = 100,
) -> list[ApprovedRecordRevision]:
    """Return approved record revisions in ascending revision order."""
    resolved = _resolve_db_path(db_path)
    init_record_store(resolved)
    with _open_connection(resolved) as conn:
        rows = conn.execute(
            """
            SELECT revision_number, previous_record_json, approved_record_json,
                   approved_record_hash, approval_timestamp, approved_announcement,
                   thread_id, a2a_request_id
            FROM approved_record_history
            ORDER BY revision_number ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        ApprovedRecordRevision(
            revision_number=row[0],
            previous_record=EventRecord.model_validate_json(row[1]),
            approved_record=EventRecord.model_validate_json(row[2]),
            approved_record_hash=row[3],
            approval_timestamp=row[4],
            approved_announcement=row[5],
            thread_id=row[6],
            a2a_request_id=row[7],
        )
        for row in rows
    ]


def commit_approved_record(
    *,
    approved_record: EventRecord,
    approved_announcement: str,
    report: FactCheckReport,
    thread_id: str,
    expected_original_hash: str | None = None,
    db_path: Path | None = None,
    before_commit_hook: Callable[[sqlite3.Connection], None] | None = None,
) -> ApprovedRecordRevision:
    """Atomically update Current Approved Event Record and append revision history.

    Runs inside a single SQLite BEGIN IMMEDIATE transaction so any validation,
    integrity, or database failure rolls back both tables cleanly.
    """
    if report.verdict != "PASS":
        raise ValueError("Cannot update approved event record: fact-check verdict is not PASS.")
    if not approved_announcement or not approved_announcement.strip():
        raise ValueError("Cannot update approved event record: announcement text is empty.")

    validated_record = EventRecord.model_validate(approved_record)
    expected_facts(validated_record)
    comparison = compare_draft(validated_record, approved_announcement)
    if comparison.discrepancies:
        raise ValueError(
            "Cannot update approved event record: approved announcement does not match "
            f"structured fields ({', '.join(d.field for d in comparison.discrepancies)})."
        )

    original_record, current_original_hash = get_original_record()
    if expected_original_hash and current_original_hash != expected_original_hash:
        raise RuntimeError(
            "Original event record SHA-256 changed during the workflow; aborting approval."
        )

    resolved = _resolve_db_path(db_path)
    init_record_store(resolved)
    new_hash = canonical_record_hash(validated_record)
    timestamp = datetime.now(timezone.utc).isoformat()
    approved_json = validated_record.model_dump_json()

    conn = _open_connection(resolved)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT revision_number, record_json FROM approved_event_record WHERE id = 1"
        ).fetchone()
        if row is None:
            previous_revision = 0
            previous_record = original_record
        else:
            previous_revision = int(row[0])
            previous_record = EventRecord.model_validate_json(row[1])

        next_revision = previous_revision + 1
        previous_json = previous_record.model_dump_json()

        conn.execute(
            """
            INSERT INTO approved_record_history (
                revision_number,
                previous_record_json,
                approved_record_json,
                approved_record_hash,
                approval_timestamp,
                approved_announcement,
                thread_id,
                a2a_request_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                next_revision,
                previous_json,
                approved_json,
                new_hash,
                timestamp,
                approved_announcement,
                thread_id,
                report.request_id,
            ),
        )
        if before_commit_hook is not None:
            before_commit_hook(conn)
        conn.execute(
            """
            INSERT INTO approved_event_record (
                id,
                revision_number,
                record_json,
                record_hash,
                updated_at,
                approved_announcement,
                source_thread_id,
                a2a_request_id
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                revision_number = excluded.revision_number,
                record_json = excluded.record_json,
                record_hash = excluded.record_hash,
                updated_at = excluded.updated_at,
                approved_announcement = excluded.approved_announcement,
                source_thread_id = excluded.source_thread_id,
                a2a_request_id = excluded.a2a_request_id
            """,
            (
                next_revision,
                approved_json,
                new_hash,
                timestamp,
                approved_announcement,
                thread_id,
                report.request_id,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()

    return ApprovedRecordRevision(
        revision_number=next_revision,
        previous_record=previous_record,
        approved_record=validated_record,
        approved_record_hash=new_hash,
        approval_timestamp=timestamp,
        approved_announcement=approved_announcement,
        thread_id=thread_id,
        a2a_request_id=report.request_id,
    )


def original_file_sha256() -> str:
    """Return the raw SHA-256 digest of the immutable original event file."""
    return hashlib.sha256(config.EVENT_RECORD_PATH.read_bytes()).hexdigest()
