"""password_policy.mfa_policy: who must use two-step sign-in.

"required" (every local account, as before), "admins" (superusers only) or
"optional". Existing sites get "required", so nothing changes on upgrade.

create_all runs before Alembic at startup and adds the column to a new
database itself, so it is added only when missing. The startup column
backfill (core.database) may add it first, nullable and without the default:
services.mfa_policy reads an empty value as "required". An older core
ignores the column and treats MFA as required again.

Revision ID: a4c8e2f6b1d9
Revises: e1a3c5e7f9b2
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "a4c8e2f6b1d9"
down_revision = "e1a3c5e7f9b2"
branch_labels = None
depends_on = None

TABLE = "password_policy"
COLUMN = "mfa_policy"


def _has_column(bind) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(TABLE):
        return True     # nothing to alter; create_all builds it whole
    return COLUMN in {c["name"] for c in insp.get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column(op.get_bind()):
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.String(length=16), nullable=False,
                      server_default="required"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table(TABLE) and COLUMN in {c["name"] for c in insp.get_columns(TABLE)}:
        op.drop_column(TABLE, COLUMN)
