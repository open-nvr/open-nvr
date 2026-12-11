"""revoked_sessions: signed-in sessions ended by logout.

Every sign-in's access and refresh tokens carry a session id (``sid``); a
logout records it here and the tokens are refused until they would have
expired anyway. Rows are pruned once past ``expires_at`` (services.sessions).

create_all runs before Alembic at startup and creates the table on a new
database itself, so it is created only when missing. An older core ignores it.

Revision ID: d3f5a7c9e1b2
Revises: c9d2e4f6a8b1
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "d3f5a7c9e1b2"
down_revision = "c9d2e4f6a8b1"
branch_labels = None
depends_on = None

TABLE = "revoked_sessions"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("sid", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_revoked_sessions_user_id", TABLE, ["user_id"])
    op.create_index("ix_revoked_sessions_expires_at", TABLE, ["expires_at"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
