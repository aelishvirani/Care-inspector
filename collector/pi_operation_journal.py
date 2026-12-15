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


def queue_acknowledgement(db_path, command_id):
    """Persist an acknowledgement for a completed simulation."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if get_command_state(db_path, command_id) != "completed":
        raise ValueError("Command not completed")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS simulation_acknowledgements (
                    command_id TEXT PRIMARY KEY,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                )
            """)

            db.execute(
                "INSERT OR IGNORE INTO simulation_acknowledgements "
                "(command_id) VALUES (?)",
                (command_id,),
            )


def pending_acknowledgements(db_path):
    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS simulation_acknowledgements (
                    command_id TEXT PRIMARY KEY,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                )
            """)

            return [
                row[0] for row in db.execute(
                    "SELECT command_id FROM simulation_acknowledgements "
                    "WHERE acknowledged = 0 ORDER BY rowid"
                )
            ]


def mark_acknowledged(db_path, command_id):
    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute(
                "UPDATE simulation_acknowledgements "
                "SET acknowledged = 1 WHERE command_id = ?",
                (command_id,),
            )


def complete_simulation(db_path, command_id):
    """Atomically persist completion and pending acknowledgement."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS operation_results (
                    command_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS simulation_acknowledgements (
                    command_id TEXT PRIMARY KEY,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                )
            """)

            result = db.execute(
                """
                INSERT OR IGNORE INTO operation_results
                (command_id, state, recorded_at)
                SELECT command_id, 'completed', ?
                FROM operation_journal
                WHERE command_id = ?
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    command_id,
                ),
            )

            if result.rowcount != 1:
                return False

            db.execute(
                "INSERT INTO simulation_acknowledgements "
                "(command_id) VALUES (?)",
                (command_id,),
            )

            return True


PHYSICAL_RESULT_STATES = {
    "physical_verified": "completed",
    "physical_already_in_state": "completed",
    "physical_rejected": "failed",
    "physical_refused": "failed",
    "physical_accepted_unverified": "uncertain",
    "physical_uncertain": "uncertain",
    "physical_written": "completed",
    "physical_completed": "completed",
    "physical_failed": "failed",
}


def _validate_detail(detail):
    import re

    if detail is None or detail == "":
        return ""

    if not isinstance(detail, str) or not re.fullmatch(
        r"[a-z0-9_]{1,64}", detail
    ):
        raise ValueError("Invalid physical result detail")

    return detail


def _ensure_physical_tables(db):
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

    db.execute("""
        CREATE TABLE IF NOT EXISTS physical_acknowledgements (
            command_id TEXT PRIMARY KEY,
            result TEXT NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0
        )
    """)

    columns = {
        row[1] for row in db.execute(
            "PRAGMA table_info(physical_acknowledgements)"
        )
    }

    # Journals written by aa0ec86 predate result details.
    if "detail" not in columns:
        db.execute(
            "ALTER TABLE physical_acknowledgements "
            "ADD COLUMN detail TEXT NOT NULL DEFAULT ''"
        )

    db.execute("""
        CREATE TABLE IF NOT EXISTS physical_claims (
            command_id TEXT PRIMARY KEY,
            operation TEXT NOT NULL,
            transmission_started_at TEXT
        )
    """)


def claim_physical_command(db_path, command_id, operation):
    """Atomically reserve a physical command and remember its kind.

    Unlike claim_command(), this enables crash recovery: a physical claim
    without a result is never left unresolved after a restart.
    """

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if operation not in {
        "physical_start", "physical_stop", "physical_custom",
    }:
        raise ValueError("Invalid physical operation")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            result = db.execute(
                "INSERT OR IGNORE INTO operation_journal "
                "(command_id, claimed_at) VALUES (?, ?)",
                (
                    command_id,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

            if result.rowcount != 1:
                return False

            db.execute(
                "INSERT INTO physical_claims "
                "(command_id, operation) VALUES (?, ?)",
                (command_id, operation),
            )

            return True


def mark_physical_transmission(db_path, command_id):
    """Durably record that a printer write is about to be transmitted.

    Must be committed before the write. After a crash, a claimed command
    with this marker is uncertain; one without it was never transmitted.
    """

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            result = db.execute("""
                UPDATE physical_claims
                SET transmission_started_at = ?
                WHERE command_id = ?
                AND transmission_started_at IS NULL
                AND command_id NOT IN (
                    SELECT command_id FROM operation_results
                )
            """, (
                datetime.now(timezone.utc).isoformat(),
                command_id,
            ))

            return result.rowcount == 1


def recover_interrupted_physical_operations(db_path):
    """Resolve physical claims left without an outcome by a crash.

    Never re-executes anything. Returns [(command_id, result)].
    """

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            rows = db.execute("""
                SELECT c.command_id, c.transmission_started_at
                FROM physical_claims c
                LEFT JOIN operation_results r
                ON c.command_id = r.command_id
                WHERE r.command_id IS NULL
                ORDER BY c.rowid
            """).fetchall()

            recovered = []
            now = datetime.now(timezone.utc).isoformat()

            for command_id, transmission in rows:
                if transmission is None:
                    result = "physical_rejected"
                    detail = "worker_interrupted_before_transmission"
                else:
                    result = "physical_uncertain"
                    detail = "worker_interrupted_during_transmission"

                db.execute("""
                    INSERT INTO operation_results
                    (command_id, state, recorded_at) VALUES (?, ?, ?)
                """, (
                    command_id,
                    PHYSICAL_RESULT_STATES[result],
                    now,
                ))

                db.execute("""
                    INSERT OR IGNORE INTO physical_acknowledgements
                    (command_id, result, detail) VALUES (?, ?, ?)
                """, (command_id, result, detail))

                recovered.append((command_id, result))

            return recovered


def complete_physical_operation(
    db_path, command_id, state, result=None, detail="",
):
    """Atomically persist an outcome and pending physical acknowledgement."""

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if state not in {"completed", "failed", "uncertain"}:
        raise ValueError("Invalid physical operation state")

    result = result or "physical_" + state

    if PHYSICAL_RESULT_STATES.get(result) != state:
        raise ValueError("Physical result does not match state")

    detail = _validate_detail(detail)

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            inserted = db.execute("""
                INSERT OR IGNORE INTO operation_results
                (command_id, state, recorded_at)
                SELECT command_id, ?, ?
                FROM operation_journal
                WHERE command_id = ?
            """, (
                state,
                datetime.now(timezone.utc).isoformat(),
                command_id,
            ))

            if inserted.rowcount != 1:
                return False

            db.execute("""
                INSERT INTO physical_acknowledgements
                (command_id, result, detail) VALUES (?, ?, ?)
            """, (command_id, result, detail))

            return True


def pending_physical_acknowledgements(db_path, with_detail=False):
    """Return [(command_id, result)] or, with_detail, 3-tuples."""
    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            rows = db.execute("""
                SELECT command_id, result, detail
                FROM physical_acknowledgements
                WHERE acknowledged = 0
                ORDER BY rowid
            """).fetchall()

            if with_detail:
                return rows

            return [(row[0], row[1]) for row in rows]


def mark_physical_acknowledged(db_path, command_id):
    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        with db:
            _ensure_physical_tables(db)

            result = db.execute("""
                UPDATE physical_acknowledgements
                SET acknowledged = 1
                WHERE command_id = ?
            """, (command_id,))

            return result.rowcount == 1
