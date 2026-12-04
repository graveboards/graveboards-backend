"""Record request status changes.

Revision ID: 4d5e6f7a8b9c
Revises: 3c4d5e6f7a8b
Create Date: 2026-12-04 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4d5e6f7a8b9c"
down_revision: str | Sequence[str] | None = "3c4d5e6f7a8b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("requests", sa.Column("status_changed_by_user_id", sa.Integer(), nullable=True))
    op.create_table(
        "request_status_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.Integer(), nullable=False),
        sa.Column("to_status", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["requests.id"],
            name=op.f("fk_request_status_events_request_id_requests"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_request_status_events")),
    )
    op.create_index("idx_request_status_events_request_id", "request_status_events", ["request_id"])


def downgrade() -> None:
    """Downgrade schema."""
    # Older code only knows rejected (-1), pending (0) and accepted (1).
    op.execute(
        "UPDATE requests SET status = CASE status "
        "WHEN 5 THEN 0 WHEN -2 THEN -1 ELSE 1 END "
        "WHERE status IN (-2, 2, 3, 4, 5)"
    )
    op.drop_index("idx_request_status_events_request_id", table_name="request_status_events")
    op.drop_table("request_status_events")
    op.drop_column("requests", "status_changed_by_user_id")
