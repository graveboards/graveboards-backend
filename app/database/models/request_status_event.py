"""Request status event model recording each status change of a request."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import mapped_column
from sqlalchemy.orm.base import Mapped
from sqlalchemy.sql.schema import ForeignKey, Index
from sqlalchemy.sql.sqltypes import DateTime, Integer, Text

from app.utils import aware_utcnow

from .base import Base


class RequestStatusEvent(Base):
    """One status change of a request."""

    __tablename__ = "request_status_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("requests.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[int] = mapped_column(Integer, nullable=False)
    to_status: Mapped[int] = mapped_column(Integer, nullable=False)
    # None for automatic changes. Kept even if the user is later removed.
    actor_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Kept here because the request's rejection_reason is overwritten by later changes.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=aware_utcnow)

    __table_args__ = (Index("idx_request_status_events_request_id", request_id),)
