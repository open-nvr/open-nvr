"""users.alarm_sound_enabled: whether the account's dashboard plays alarm sounds.

An administrator turns it off for an account that should see alerts without
hearing them; the visual alerts are unaffected. Every existing account gets
true, so nothing changes on upgrade.

create_all runs before Alembic at startup and adds the column to a new
database itself, so it is added only when missing. The startup column
backfill (core.database) may add it first, nullable and without the default:
the API reads an empty value as true. An older core ignores the column.

Revision ID: b7d1f3a5c9e2
Revises: a4c8e2f6b1d9
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "b7d1f3a5c9e2"
down_revision = "a4c8e2f6b1d9"
branch_labels = None
depends_on = None

TABLE = "users"
COLUMN = "alarm_sound_enabled"


def _has_column(bind) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return True     # nothing to alter; create_all builds it whole
    return COLUMN in {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column(op.get_bind()):
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.Boolean(), nullable=False,
                      server_default=sa.true()),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table(TABLE) and COLUMN in {c["name"] for c in insp.get_columns(TABLE)}:
        op.drop_column(TABLE, COLUMN)
