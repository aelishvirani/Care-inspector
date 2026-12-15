from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class PiQueuedCommand(Base):
    __tablename__ = "pi_queued_commands"

    command_id: Mapped[str] = mapped_column(
        String(36), primary_key=True
    )

    hardware_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True
    )

    device_id: Mapped[str] = mapped_column(
        String, ForeignKey("devices.device_id"),
        nullable=False, index=True
    )

    command: Mapped[str] = mapped_column(
        String(32), nullable=False
    )

    state: Mapped[str] = mapped_column(
        String(32), default="queued",
        nullable=False, index=True
    )

    requested_by: Mapped[str] = mapped_column(
        String(255), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    result_message: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )

    # Hex of a custom Modbus register write (physical_custom only).
    payload: Mapped[str | None] = mapped_column(
        String(512), nullable=True
    )


def ensure_queue_columns(engine):
    """Add columns introduced after the table was first created."""
    from sqlalchemy import inspect, text

    columns = {
        column["name"]
        for column in inspect(engine).get_columns("pi_queued_commands")
    }

    if "payload" not in columns:
        with engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE pi_queued_commands ADD COLUMN payload VARCHAR(512)"
            ))


# Signed Pi results for physical commands and what each one proves.
# physical_execution is True only when the Pi signed that the write was
# accepted AND the requested printer state was read back afterwards.
PHYSICAL_OUTCOMES = {
    "physical_verified": {
        "state": "completed", "transmitted": True,
        "accepted": True, "verified": True,
    },
    "physical_already_in_state": {
        "state": "completed", "transmitted": False,
        "accepted": False, "verified": True,
    },
    "physical_rejected": {
        "state": "failed", "transmitted": False,
        "accepted": False, "verified": False,
    },
    "physical_refused": {
        "state": "failed", "transmitted": True,
        "accepted": False, "verified": False,
    },
    "physical_accepted_unverified": {
        "state": "uncertain", "transmitted": True,
        "accepted": True, "verified": False,
    },
    "physical_uncertain": {
        "state": "uncertain", "transmitted": None,
        "accepted": None, "verified": False,
    },
    # Custom register write: sent and accepted, effect not read back.
    "physical_written": {
        "state": "completed", "transmitted": True,
        "accepted": True, "verified": False,
    },
    # Legacy codes from Pi software before execution integration.
    "physical_completed": {
        "state": "completed", "transmitted": None,
        "accepted": None, "verified": None,
    },
    "physical_failed": {
        "state": "failed", "transmitted": None,
        "accepted": None, "verified": None,
    },
}


def physical_result_message(result, detail=""):
    return result + (":" + detail if detail else "")


def describe_physical_result(state, result_message):
    """Expose what is known about a physical command's outcome."""
    result, _, detail = (result_message or "").partition(":")

    # A late Pi result after administrator resolution.
    if result.startswith("resolved"):
        result, _, detail = detail.partition(":")

    outcome = PHYSICAL_OUTCOMES.get(result)

    if outcome is None:
        return {
            "result": None,
            "result_detail": None,
            "transmitted": None,
            "accepted": None,
            "verified": None,
            "physical_execution": False,
        }

    return {
        "result": result.removeprefix("physical_"),
        "result_detail": detail or None,
        "transmitted": outcome["transmitted"],
        "accepted": outcome["accepted"],
        "verified": outcome["verified"],
        "physical_execution": (
            state == "completed" and result == "physical_verified"
        ),
    }
