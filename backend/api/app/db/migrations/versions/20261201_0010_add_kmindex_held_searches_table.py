"""add kmindex held searches table"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261201_0010"
down_revision = "20261201_0009"
branch_labels = None
depends_on = None

TARGET = "ck_kmindex_notifications_target"


def _uuid_type():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(length=36)


def _replace_target_check(condition: str) -> None:
    # SQLite can't alter a constraint in place; batch mode rebuilds the table.
    with op.batch_alter_table("kmindex_notifications", recreate="auto") as batch:
        batch.drop_constraint(TARGET, type_="check")
        batch.create_check_constraint(TARGET, condition)


def upgrade() -> None:
    op.create_table(
        "kmindex_held_searches",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column("search_key", sa.Text(), nullable=False),
        sa.Column("submission", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("tool_request_id", sa.Text(), nullable=True),
        sa.Column("galaxy_job_id", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_kmindex_held_searches_status_created_at",
        "kmindex_held_searches",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_kmindex_held_searches_search_key",
        "kmindex_held_searches",
        ["search_key"],
    )
    op.add_column(
        "kmindex_notifications", sa.Column("hold_id", _uuid_type(), nullable=True)
    )
    op.create_index(
        "ix_kmindex_notifications_hold_id", "kmindex_notifications", ["hold_id"]
    )
    _replace_target_check(
        "galaxy_job_id IS NOT NULL OR tool_request_id IS NOT NULL "
        "OR hold_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM kmindex_notifications WHERE hold_id IS NOT NULL "
        "AND galaxy_job_id IS NULL AND tool_request_id IS NULL"
    )
    _replace_target_check("galaxy_job_id IS NOT NULL OR tool_request_id IS NOT NULL")
    op.drop_index(
        "ix_kmindex_notifications_hold_id", table_name="kmindex_notifications"
    )
    with op.batch_alter_table("kmindex_notifications") as batch:
        batch.drop_column("hold_id")
    op.drop_index(
        "ix_kmindex_held_searches_search_key", table_name="kmindex_held_searches"
    )
    op.drop_index(
        "ix_kmindex_held_searches_status_created_at",
        table_name="kmindex_held_searches",
    )
    op.drop_table("kmindex_held_searches")
