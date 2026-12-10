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
