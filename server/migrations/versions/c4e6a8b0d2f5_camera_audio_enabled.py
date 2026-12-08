"""Camera audio: cameras.audio_enabled and camera_permissions.can_hear.

* ``cameras.audio_enabled``: an administrator's audio on/off switch per
  camera. NULL or true means on, so every existing camera keeps its audio.
* ``camera_permissions.can_hear``: whether a user granted a camera may hear
  it. NULL or true means yes, so every existing grant keeps its audio.

Sound only: video, recording and detection do not read either column.

create_all runs before Alembic at startup and adds the columns to a new
database itself, and the startup column backfill (core.database) may add them
first, so each is added only when missing. An older core ignores them.

Revision ID: c4e6a8b0d2f5
Revises: b7d1f3a5c9e2
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "c4e6a8b0d2f5"
down_revision = "b7d1f3a5c9e2"
branch_labels = None
depends_on = None

COLUMNS = (("cameras", "audio_enabled"), ("camera_permissions", "can_hear"))


def _missing(bind, table: str, column: str) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(table):
        return False    # nothing to alter; create_all builds it whole
    return column not in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, column in COLUMNS:
        if _missing(bind, table, column):
            op.add_column(table, sa.Column(column, sa.Boolean(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    for table, column in COLUMNS:
        if insp.has_table(table) and column in {c["name"] for c in insp.get_columns(table)}:
            op.drop_column(table, column)
