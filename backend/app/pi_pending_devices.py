"""Untrusted, pre-registration Pi sightings. Separate from trusted devices."""
from datetime import datetime
from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base


class PiPendingDevice(Base):
    __tablename__ = "pi_pending_devices"

    hardware_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    public_key_b64: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    hostname: Mapped[str] = mapped_column(String(128), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    mac_address: Mapped[str] = mapped_column(String(17), nullable=False, default="")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
