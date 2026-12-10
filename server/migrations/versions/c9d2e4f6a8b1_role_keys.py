"""roles.key: the built-in roles' stable key.

Code and single sign-on used to find the built-in roles by display name,
which an administrator may change. ``key`` is set once for the rows named
``admin``, ``operator`` and ``viewer`` and never changes afterwards; roles an
administrator created have none.

create_all runs before Alembic at startup and adds the column to a new
database itself, so it is added only when missing. The keys are also filled
on every start by core.roles.assign_builtin_keys, which covers a column the
startup column backfill added. An older core ignores the column.

Revision ID: c9d2e4f6a8b1
Revises: e2a4c6b8d0f1
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "c9d2e4f6a8b1"
down_revision = "e2a4c6b8d0f1"
branch_labels = None
depends_on = None

TABLE = "roles"
COLUMN = "key"
BUILTIN = ("admin", "operator", "viewer")


def _columns(bind) -> set[str] | None:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return None
    return {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _columns(bind)
    if cols is None:
        return          # nothing to alter; create_all builds it whole
    if COLUMN not in cols:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(32), nullable=True))
        op.create_index("ix_roles_key", TABLE, [COLUMN], unique=True)
    roles = sa.table(TABLE, sa.column("name"), sa.column(COLUMN))
    for key in BUILTIN:
        taken = bind.execute(sa.select(roles.c.name).where(roles.c.key == key)).first()
        if taken is None:
            bind.execute(roles.update()
                         .where(roles.c.name == key, roles.c.key.is_(None))
                         .values(key=key))


def downgrade() -> None:
    bind = op.get_bind()
    cols = _columns(bind)
    if cols and COLUMN in cols:
        insp = sa.inspect(bind)
        if "ix_roles_key" in {i["name"] for i in insp.get_indexes(TABLE)}:
            op.drop_index("ix_roles_key", table_name=TABLE)
        op.drop_column(TABLE, COLUMN)
