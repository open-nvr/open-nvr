"""api_tokens.suspended_at / suspended_reason.

An administrator's password or two-factor reset now suspends the user's
API tokens (RBAC plan D17): they stop working until their owner, signed in
with the new credentials, resumes them. Nothing is suspended by the
upgrade itself.

create_all runs before Alembic at startup and adds the columns to a new
database itself, so each is added only when missing. An older core ignores
the columns, so a suspended token works again there.

Revision ID: f5a7b9c1d3e4
Revises: e4f6a8b0c2d3
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "f5a7b9c1d3e4"
down_revision = "e4f6a8b0c2d3"
branch_labels = None
depends_on = None

TABLE = "api_tokens"
COLUMNS = {
    "suspended_at": lambda: sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
    "suspended_reason": lambda: sa.Column("suspended_reason", sa.String(32), nullable=True),
}


def _columns(bind) -> set[str] | None:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return None
    return {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    cols = _columns(op.get_bind())
    if cols is None:
        return          # create_all builds it whole
    for name, make in COLUMNS.items():
        if name not in cols:
            op.add_column(TABLE, make())


def downgrade() -> None:
    cols = _columns(op.get_bind()) or set()
    for name in COLUMNS:
        if name in cols:
            op.drop_column(TABLE, name)
