"""One-time physical confirmation for an untrusted cloud pairing attempt.

Only a salted digest is stored; the displayed code is returned to the Pi
in the single successful Ed25519 proof response, never from a GET route.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class PiPhysicalConfirmation(Base):
    __tablename__ = "pi_physical_confirmations"

    pairing_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pi_pairing_attempts.pairing_id"),
        primary_key=True,
    )
    salt_b64: Mapped[str] = mapped_column(String(32), nullable=False)
    code_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
