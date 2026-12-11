"""footage_requests: two-person approval for footage export and deletion.

RBAC P6-5. A new table; the policy that uses it is off by default, so
nothing changes on upgrade. create_all runs before Alembic at startup and
creates it on a new database, so it is created only when missing.

Revision ID: e0f2a4b6c8d5
Revises: d9e1f3a5b7c4
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "e0f2a4b6c8d5"
down_revision = "d9e1f3a5b7c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("footage_requests"):
        return
    op.create_table(
        "footage_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("camera_id", sa.Integer(), sa.ForeignKey("cameras.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("use_by", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_footage_requests_id", "footage_requests", ["id"])
    op.create_index("ix_footage_requests_camera_id", "footage_requests", ["camera_id"])
    op.create_index("ix_footage_requests_requested_by", "footage_requests", ["requested_by"])
    op.create_index("ix_footage_requests_state", "footage_requests", ["state"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("footage_requests"):
        op.drop_table("footage_requests")
