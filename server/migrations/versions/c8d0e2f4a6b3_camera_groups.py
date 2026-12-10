"""camera_groups: named sets of cameras that roles and people reach per tier.

RBAC P6-1. A new feature: nothing is given to anyone on upgrade. create_all
runs before Alembic at startup and creates the tables on a new database
itself, so each is created only when missing. An older core ignores them.

Revision ID: c8d0e2f4a6b3
Revises: b7c9d1e3f5a2
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "c8d0e2f4a6b3"
down_revision = "b7c9d1e3f5a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("camera_groups"):
        op.create_table(
            "camera_groups",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False, unique=True),
            sa.Column("description", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                      nullable=False),
        )
        op.create_index("ix_camera_groups_id", "camera_groups", ["id"])
    if not insp.has_table("camera_group_members"):
        op.create_table(
            "camera_group_members",
            sa.Column("group_id", sa.Integer(),
                      sa.ForeignKey("camera_groups.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("camera_id", sa.Integer(),
                      sa.ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True),
        )
        op.create_index("ix_camera_group_members_camera_id", "camera_group_members", ["camera_id"])
    if not insp.has_table("camera_group_access"):
        op.create_table(
            "camera_group_access",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("group_id", sa.Integer(),
                      sa.ForeignKey("camera_groups.id", ondelete="CASCADE"), nullable=False),
            sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"),
                      nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=True),
            sa.Column("can_view", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("can_manage", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("can_hear", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.UniqueConstraint("group_id", "role_id", name="uq_camera_group_role"),
            sa.UniqueConstraint("group_id", "user_id", name="uq_camera_group_user"),
        )
        for col in ("id", "group_id", "role_id", "user_id"):
            op.create_index(f"ix_camera_group_access_{col}", "camera_group_access", [col])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in ("camera_group_access", "camera_group_members", "camera_groups"):
        if insp.has_table(table):
            op.drop_table(table)
