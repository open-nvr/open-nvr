"""Camera ownership becomes an ordinary grant.

Owning a camera (``cameras.owner_id``) used to give full rights on it in
some checks and none in others. From this revision ``owner_id`` only
records who added the camera; access comes from ``camera_permissions``
alone, and adding a camera writes its creator a view+manage grant.

So nobody loses access on upgrade, every live owner gets the grant they
had in effect: a new row with view+manage+hear, or their existing row
raised to view+manage with sound (owners always heard their cameras).
Binned cameras are included, so an owner keeps the history they could
play. Owners whose user row is gone are skipped.

Safe to run twice: a row already at view+manage is left alone.

Downgrade does nothing. The rows are real grants an administrator may
have edited since, and the older core, which also honours owner_id,
accepts the extra rows unchanged.

Revision ID: d3e5f7a9b1c2
Revises: c9d2e4f6a8b1
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "d3e5f7a9b1c2"
down_revision = "c9d2e4f6a8b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not (insp.has_table("cameras") and insp.has_table("camera_permissions")
            and insp.has_table("users")):
        return
    perm_cols = {c["name"] for c in insp.get_columns("camera_permissions")}
    has_hear = "can_hear" in perm_cols

    cameras = sa.table("cameras", sa.column("id"), sa.column("owner_id"))
    users = sa.table("users", sa.column("id"))
    cols = [sa.column("id"), sa.column("user_id"), sa.column("camera_id"),
            sa.column("can_view"), sa.column("can_manage")]
    if has_hear:
        cols.append(sa.column("can_hear"))
    perms = sa.table("camera_permissions", *cols)

    owned = bind.execute(
        sa.select(cameras.c.id, cameras.c.owner_id)
        .join(users, users.c.id == cameras.c.owner_id)
    ).all()
    for camera_id, owner_id in owned:
        row = bind.execute(
            sa.select(perms).where(perms.c.camera_id == camera_id,
                                   perms.c.user_id == owner_id)
        ).first()
        full = {"can_view": True, "can_manage": True}
        if has_hear:
            full["can_hear"] = True
        if row is None:
            bind.execute(perms.insert().values(
                user_id=owner_id, camera_id=camera_id, **full))
            continue
        current = row._mapping
        if (current["can_view"] and current["can_manage"]
                and (not has_hear or current["can_hear"] is not False)):
            continue
        bind.execute(perms.update().where(perms.c.id == current["id"]).values(**full))


def downgrade() -> None:
    pass
