# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""user_permission_overrides: a permission set for one user over their role.

``allow`` true grants the permission to that user, false denies it; no row
means the role decides, so an existing site changes nothing until an
administrator sets one (#1154).

create_all runs before Alembic at startup, so the table is created only
when missing.

Revision ID: d5f7a9c1e3b6
Revises: c4e6a8b0d2f5
Create Date: 2026-12-08
"""
import sqlalchemy as sa
from alembic import op

revision = "d5f7a9c1e3b6"
down_revision = "c4e6a8b0d2f5"
branch_labels = None
depends_on = None

TABLE = "user_permission_overrides"


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(),
                      sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("permission_id", sa.Integer(),
                      sa.ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False),
            sa.Column("allow", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("created_by", sa.Integer(),
                      sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.UniqueConstraint("user_id", "permission_id",
                                name="uq_user_permission_override"),
        )
    existing = {ix["name"] for ix in sa.inspect(bind).get_indexes(TABLE)}
    for col in ("id", "user_id", "permission_id"):
        name = f"ix_{TABLE}_{col}"
        if name not in existing:
            op.create_index(name, TABLE, [col])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
