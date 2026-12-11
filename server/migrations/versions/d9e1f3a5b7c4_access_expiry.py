"""access expiry: an end date on overrides, extra roles, camera grants and
a person's camera-group access.

RBAC P6-4. A nullable column on each; every existing row stays open-ended,
so nothing changes on upgrade. create_all does not add columns to existing
tables, so each is added only when missing. An older core ignores them.

Revision ID: d9e1f3a5b7c4
Revises: c8d0e2f4a6b3
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "d9e1f3a5b7c4"
down_revision = "c8d0e2f4a6b3"
branch_labels = None
depends_on = None

TABLES = ("user_permission_overrides", "user_extra_roles", "camera_permissions",
          "camera_group_access")


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in TABLES:
        if not insp.has_table(table):
            continue
        cols = {c["name"] for c in insp.get_columns(table)}
        if "expires_at" not in cols:
            op.add_column(table, sa.Column("expires_at", sa.DateTime(timezone=True),
                                           nullable=True))
        indexes = {i["name"] for i in insp.get_indexes(table)}
        if f"ix_{table}_expires_at" not in indexes:
            op.create_index(f"ix_{table}_expires_at", table, ["expires_at"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in TABLES:
        if not insp.has_table(table):
            continue
        indexes = {i["name"] for i in insp.get_indexes(table)}
        if f"ix_{table}_expires_at" in indexes:
            op.drop_index(f"ix_{table}_expires_at", table_name=table)
        if "expires_at" in {c["name"] for c in insp.get_columns(table)}:
            with op.batch_alter_table(table) as batch:
                batch.drop_column("expires_at")
