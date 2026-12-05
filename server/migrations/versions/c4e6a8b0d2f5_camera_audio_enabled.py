"""cameras.audio_enabled: an administrator's audio on/off switch per camera.

NULL or true means on, so every existing camera keeps its audio. Sound only:
video, recording and detection do not read it.

create_all runs before Alembic at startup and adds the column to a new
database itself, and the startup column backfill (core.database) may add it
first, so it is added only when missing. An older core ignores the column.

Revision ID: c4e6a8b0d2f5
Revises: a4c8e2f6b1d9
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "c4e6a8b0d2f5"
down_revision = "b7d1f3a5c9e2"
branch_labels = None
depends_on = None

TABLE = "cameras"
COLUMN = "audio_enabled"


def _has_column(bind) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return True     # nothing to alter; create_all builds it whole
    return COLUMN in {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column(op.get_bind()):
        op.add_column(TABLE, sa.Column(COLUMN, sa.Boolean(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table(TABLE) and COLUMN in {c["name"] for c in insp.get_columns(TABLE)}:
        op.drop_column(TABLE, COLUMN)
