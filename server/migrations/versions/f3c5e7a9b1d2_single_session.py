"""single sign-in: the open sessions of each account, and why one ended.

user_sessions records each sign-in (device, address, last use);
revoked_sessions.reason says when a newer sign-in replaced a session. The
policy that uses them is off by default, so nothing changes on upgrade.
create_all creates new tables but never adds columns, so each piece is
added only when missing.

Revision ID: f3c5e7a9b1d2
Revises: e0f2a4b6c8d5
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "f3c5e7a9b1d2"
down_revision = "e0f2a4b6c8d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("user_sessions"):
        op.create_table(
            "user_sessions",
            sa.Column("sid", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("method", sa.String(20), nullable=True),
            sa.Column("ip", sa.String(64), nullable=True),
            sa.Column("user_agent", sa.String(300), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
        op.create_index("ix_user_sessions_last_seen_at", "user_sessions", ["last_seen_at"])
    if insp.has_table("revoked_sessions"):
        cols = {c["name"] for c in insp.get_columns("revoked_sessions")}
        if "reason" not in cols:
            op.add_column("revoked_sessions", sa.Column("reason", sa.String(20), nullable=True))


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("revoked_sessions") and "reason" in {
            c["name"] for c in insp.get_columns("revoked_sessions")}:
        with op.batch_alter_table("revoked_sessions") as batch:
            batch.drop_column("reason")
    if insp.has_table("user_sessions"):
        op.drop_table("user_sessions")
