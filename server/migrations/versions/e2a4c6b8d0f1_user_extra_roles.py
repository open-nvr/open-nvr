# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""user_extra_roles: roles a user holds besides their primary one.

The user holds the permissions of all their roles added together; no row
means only the primary role (``users.role_id``) counts, so an existing site
changes nothing until an administrator adds one (#1154 step 6).

create_all runs before Alembic at startup, so the table is created only
when missing.

Revision ID: e2a4c6b8d0f1
Revises: d5f7a9c1e3b6
Create Date: 2026-12-08
"""
import sqlalchemy as sa
from alembic import op

revision = "e2a4c6b8d0f1"
down_revision = "d5f7a9c1e3b6"
branch_labels = None
depends_on = None

TABLE = "user_extra_roles"


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(),
                      sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("role_id", sa.Integer(),
                      sa.ForeignKey("roles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("created_by", sa.Integer(),
                      sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.UniqueConstraint("user_id", "role_id", name="uq_user_extra_role"),
        )
    existing = {ix["name"] for ix in sa.inspect(bind).get_indexes(TABLE)}
    for col in ("id", "user_id", "role_id"):
        name = f"ix_{TABLE}_{col}"
        if name not in existing:
            op.create_index(name, TABLE, [col])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
