"""add kmindex notifications table"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261201_0009"
down_revision = "20261107_0008"
branch_labels = None
depends_on = None


def _uuid_type():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(length=36)


def upgrade() -> None:
    op.create_table(
        "kmindex_notifications",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column("galaxy_job_id", sa.Text(), nullable=True),
        sa.Column("tool_request_id", sa.Text(), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("result_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "galaxy_job_id IS NOT NULL OR tool_request_id IS NOT NULL",
            name="ck_kmindex_notifications_target",
        ),
    )
    # The watcher filters on status = 'pending'; the deadline sweep and the
    # purge read each status by age.
    op.create_index(
        "ix_kmindex_notifications_status_created_at",
        "kmindex_notifications",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_kmindex_notifications_status_created_at",
        table_name="kmindex_notifications",
    )
    op.drop_table("kmindex_notifications")
