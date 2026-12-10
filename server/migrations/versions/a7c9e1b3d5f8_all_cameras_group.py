"""All cameras group and role camera grants.

Camera groups become plain sets of cameras that roles and people are given
(Roles and Users pages). Two changes:

* A built-in group "All cameras" (``camera_groups.key = 'all'``) that holds
  every camera there is, including ones added later. It replaces the role
  "Every camera" tiers: each role's ``all_cameras_*`` ticks become the same
  tiers on this group, so nobody gains or loses a camera. The old columns
  stay (an older core still reads them) but are no longer read.
* ``role_camera_access``: a role's tiers on one camera, as a
  CameraPermission grant is for a person.

create_all runs before Alembic at startup and creates a new table (and a
new database whole) itself, so each step runs only when needed. A group a
site already named "All cameras" is renamed "All cameras (custom)".

Revision ID: a7c9e1b3d5f8
Revises: f3c5e7a9b1d2
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "a7c9e1b3d5f8"
down_revision = "f3c5e7a9b1d2"
branch_labels = None
depends_on = None

ALL_KEY = "all"
ALL_NAME = "All cameras"
FLAGS = ("all_cameras_view", "all_cameras_manage", "all_cameras_hear")


def _cols(insp, table: str) -> set[str]:
    return {c["name"] for c in insp.get_columns(table)} if insp.has_table(table) else set()


def _all_group_id(bind) -> int:
    row = bind.execute(sa.text("SELECT id FROM camera_groups WHERE key = :k"),
                       {"k": ALL_KEY}).first()
    if row:
        return row[0]
    bind.execute(sa.text("UPDATE camera_groups SET name = :new WHERE name = :old"),
                 {"new": f"{ALL_NAME} (custom)", "old": ALL_NAME})
    bind.execute(sa.text("INSERT INTO camera_groups (name, description, key) "
                         "VALUES (:n, :d, :k)"),
                 {"n": ALL_NAME, "d": "Every camera, including cameras added later",
                  "k": ALL_KEY})
    return bind.execute(sa.text("SELECT id FROM camera_groups WHERE key = :k"),
                        {"k": ALL_KEY}).scalar_one()


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("camera_groups"):
        return                      # create_all builds everything
    if "key" not in _cols(insp, "camera_groups"):
        op.add_column("camera_groups", sa.Column("key", sa.String(32), nullable=True))
        op.create_index("ix_camera_groups_key", "camera_groups", ["key"], unique=True)
    if not insp.has_table("role_camera_access"):
        op.create_table(
            "role_camera_access",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("camera_id", sa.Integer(),
                      sa.ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False),
            sa.Column("can_view", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("can_manage", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("can_hear", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.UniqueConstraint("role_id", "camera_id", name="uq_role_camera"),
        )
        for col in ("id", "role_id", "camera_id"):
            op.create_index(f"ix_role_camera_access_{col}", "role_camera_access", [col])

    group_id = _all_group_id(bind)
    if not set(FLAGS) <= _cols(insp, "roles"):
        return
    roles = bind.execute(sa.text(
        "SELECT id, all_cameras_view, all_cameras_manage, all_cameras_hear FROM roles "
        "WHERE all_cameras_view OR all_cameras_manage OR all_cameras_hear")).all()
    for rid, view, manage, hear in roles:
        have = bind.execute(sa.text(
            "SELECT id, can_view, can_manage, can_hear FROM camera_group_access "
            "WHERE group_id = :g AND role_id = :r"), {"g": group_id, "r": rid}).first()
        if have is None:
            bind.execute(sa.text(
                "INSERT INTO camera_group_access (group_id, role_id, can_view, can_manage, "
                "can_hear) VALUES (:g, :r, :v, :m, :h)"),
                {"g": group_id, "r": rid, "v": bool(view), "m": bool(manage),
                 "h": bool(hear)})
        else:
            bind.execute(sa.text(
                "UPDATE camera_group_access SET can_view = :v, can_manage = :m, can_hear = :h "
                "WHERE id = :id"),
                {"id": have[0], "v": bool(view or have[1]), "m": bool(manage or have[2]),
                 "h": bool(hear or have[3])})


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("camera_groups") or "key" not in _cols(insp, "camera_groups"):
        return
    row = bind.execute(sa.text("SELECT id FROM camera_groups WHERE key = :k"),
                       {"k": ALL_KEY}).first()
    if row is not None:
        group_id = row[0]
        if set(FLAGS) <= _cols(insp, "roles"):
            for rid, view, manage, hear in bind.execute(sa.text(
                    "SELECT role_id, can_view, can_manage, can_hear FROM camera_group_access "
                    "WHERE group_id = :g AND role_id IS NOT NULL"), {"g": group_id}).all():
                bind.execute(sa.text(
                    "UPDATE roles SET all_cameras_view = :v, all_cameras_manage = :m, "
                    "all_cameras_hear = :h WHERE id = :r"),
                    {"r": rid, "v": bool(view), "m": bool(manage), "h": bool(hear)})
        bind.execute(sa.text("DELETE FROM camera_group_access WHERE group_id = :g"),
                     {"g": group_id})
        bind.execute(sa.text("DELETE FROM camera_groups WHERE id = :g"), {"g": group_id})
    if insp.has_table("role_camera_access"):
        op.drop_table("role_camera_access")
    with op.batch_alter_table("camera_groups") as batch:
        if "ix_camera_groups_key" in {i["name"] for i in insp.get_indexes("camera_groups")}:
            batch.drop_index("ix_camera_groups_key")
        batch.drop_column("key")
