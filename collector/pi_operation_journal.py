"""Persistent duplicate protection for future printer operations."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from uuid import UUID


def claim_command(db_path, command_id):
    """Atomically reserve a command ID before execution."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_journal (
                    command_id TEXT PRIMARY KEY,
                    claimed_at TEXT NOT NULL
                )
            """)

            result = db.execute(
                "INSERT OR IGNORE INTO operation_journal "
                "(command_id, claimed_at) VALUES (?, ?)",
                (
                    command_id,
                    datetime.now(timezone.utc).isoformat()
                )
            )

            return result.rowcount == 1


def record_result(db_path, command_id, state):
    """Persist an operation outcome without permitting re-execution."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if state not in {"completed", "failed", "uncertain"}:
        raise ValueError("Invalid operation state")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_journal (
                    command_id TEXT PRIMARY KEY,
                    claimed_at TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_results (
                    command_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                )
            """)

            result = db.execute(
                """
                INSERT OR IGNORE INTO operation_results
                (command_id, state, recorded_at)
                SELECT command_id, ?, ?
                FROM operation_journal
                WHERE command_id = ?
                """,
                (
                    state,
                    datetime.now(timezone.utc).isoformat(),
                    command_id
                )
            )

            return result.rowcount == 1


def get_command_state(db_path, command_id):
    """Read persistent command state without executing anything."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_journal (
                    command_id TEXT PRIMARY KEY,
                    claimed_at TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_results (
                    command_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                )
            """)

            row = db.execute("""
                SELECT r.state
                FROM operation_journal j
                LEFT JOIN operation_results r
                ON j.command_id = r.command_id
                WHERE j.command_id = ?
            """, (command_id,)).fetchone()

            if row is None:
                return "unknown"

            return row[0] or "claimed"
