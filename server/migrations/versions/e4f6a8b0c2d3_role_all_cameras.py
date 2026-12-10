"""roles.all_cameras_*: a role may reach every camera, per tier.

Without it a manager or operator must be granted every new camera by hand,
which pushes sites to make people superusers. ``all_cameras_view``,
``all_cameras_manage`` and ``all_cameras_hear`` cover every camera,
including ones added later; they work like a grant on each (the
permission for the action is still checked by the route).

create_all runs before Alembic at startup and adds the columns to a new
database itself, so each is added only when missing. Nothing is turned
on: every role keeps exactly the cameras it reached before. An older core
ignores the columns.

Revision ID: e4f6a8b0c2d3
Revises: d3e5f7a9b1c2
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "e4f6a8b0c2d3"
down_revision = "d3e5f7a9b1c2"
branch_labels = None
depends_on = None

TABLE = "roles"
COLUMNS = ("all_cameras_view", "all_cameras_manage", "all_cameras_hear")


def _columns(bind) -> set[str] | None:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return None
    return {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    cols = _columns(op.get_bind())
    if cols is None:
        return          # create_all builds it whole
    for name in COLUMNS:
        if name not in cols:
            op.add_column(TABLE, sa.Column(name, sa.Boolean(), nullable=False,
                                           server_default=sa.false()))


def downgrade() -> None:
    cols = _columns(op.get_bind()) or set()
    for name in COLUMNS:
        if name in cols:
            op.drop_column(TABLE, name)
