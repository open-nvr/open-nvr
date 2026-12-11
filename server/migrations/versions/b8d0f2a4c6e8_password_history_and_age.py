# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""password history and password age (#1253)

The password policy's "remember the last N passwords" and "expire after N
days" were stored but nothing enforced them. Enforcing them needs:

* ``password_history``: earlier password hashes, per account;
* ``users.password_changed_at``: when the password was last set.

Existing accounts get the upgrade time as their ``password_changed_at``, so
a site with an expiry already saved does not lock everyone out at once:
the clock starts at the upgrade.

Revision ID: b8d0f2a4c6e8
Revises: f7b9d1e3a5c6
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "b8d0f2a4c6e8"
down_revision = "f7b9d1e3a5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE users SET password_changed_at = now() WHERE password_changed_at IS NULL")
    op.create_table(
        "password_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_password_history_id", "password_history", ["id"])
    op.create_index("ix_password_history_user_id", "password_history", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_password_history_user_id", table_name="password_history")
    op.drop_index("ix_password_history_id", table_name="password_history")
    op.drop_table("password_history")
    op.drop_column("users", "password_changed_at")
