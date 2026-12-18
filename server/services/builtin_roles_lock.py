# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Once per site: put the built-in roles back to their definitions without
changing anyone's access.

Before this release an administrator could rename a built-in role and change
its permissions. Now nobody can (core.roles), so a site's ``viewer`` means
what ``viewer`` means everywhere. A site that had changed one keeps what it
made, as a role of its own:

* **Permissions changed** (operator or viewer): a copy is made with the
  role's permissions, description and cameras, named as the site had named
  the built-in role, or "<key> (custom)" if it kept the name. Everyone who
  held the built-in role holds the copy instead, with the same end date;
  single sign-on maps, its default role, the single-session policy and the
  roles single sign-on gave each person point at the copy. Then the built-in
  role gets its default permissions back. Nobody gains or loses anything.
* **Only renamed**: the role takes its key back as its name; single sign-on
  map entries that named it by its old name name it by its key.
* **admin**: it always gives full access, so it only gets its name, its
  description and any permission it lacks back.

Descriptions are reset in every case. A record of what was done is kept
under :data:`STORE_KEY` and a system event names the copies.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from core import roles as builtin
from core.logging_config import main_logger as log

STORE_KEY = "builtin_roles_locked"
EVENT_TYPE = "builtin_roles_locked"
_OIDC_KEY = "auth.oidc"
_SINGLE_SESSION_KEY = "single_session"


def _get(db: Session, key: str):
    from models import SecuritySetting

    row = db.query(SecuritySetting).filter(SecuritySetting.key == key).first()
    if row is None:
        return None, None
    try:
        return row, json.loads(row.json_value)
    except (TypeError, ValueError):
        return row, None


def _put(db: Session, key: str, value) -> None:
    from models import SecuritySetting

    row, _ = _get(db, key)
    if row is None:
        db.add(SecuritySetting(key=key, json_value=json.dumps(value)))
    else:
        row.json_value = json.dumps(value)


def _free_name(db: Session, wanted: str, *, besides: int | None = None) -> str:
    """``wanted``, or ``wanted (2)``, ``(3)``… if a role other than
    ``besides`` already has it. Role names are at most 50 characters."""
    from models import Role

    def taken(name: str) -> bool:
        q = db.query(Role.id).filter(Role.name == name)
        if besides is not None:
            q = q.filter(Role.id != besides)
        return q.first() is not None

    name, n = wanted[:50], 2
    while taken(name):
        suffix = f" ({n})"
        name, n = wanted[:50 - len(suffix)] + suffix, n + 1
    return name


def _repoint_sso(db: Session, role, copy, old_name: str) -> int:
    """Single sign-on maps and its default role point at ``copy`` instead
    of ``role``. Returns how many entries changed."""
    _, cfg = _get(db, _OIDC_KEY)
    if not isinstance(cfg, dict):
        return 0
    changed = 0
    names = {str(role.id), str(role.key), old_name}
    role_map = cfg.get("role_map")
    if isinstance(role_map, dict):
        for value, target in list(role_map.items()):
            if str(target).strip() in names:
                role_map[value] = str(copy.id)
                changed += 1
    if cfg.get("default_role_id") == role.id:
        cfg["default_role_id"] = copy.id
        changed += 1
    if changed:
        _put(db, _OIDC_KEY, cfg)
    return changed


def _rename_in_sso_map(db: Session, old_name: str, key: str) -> int:
    """Map entries that named a renamed built-in role by that name name it
    by its key, which a custom role can never take over (services.oidc)."""
    _, cfg = _get(db, _OIDC_KEY)
    role_map = cfg.get("role_map") if isinstance(cfg, dict) else None
    if not isinstance(role_map, dict):
        return 0
    changed = 0
    for value, target in list(role_map.items()):
        if str(target).strip() == old_name:
            role_map[value] = key
            changed += 1
    if changed:
        _put(db, _OIDC_KEY, cfg)
    return changed


def _copy(db: Session, role, name: str, held_ids: set[int]):
    """A role of the site's own with ``role``'s permissions and cameras, and
    everyone who held ``role`` moved to it. Returns (copy, people moved)."""
    from models import (
        CameraGroupAccess,
        Role,
        RoleCameraAccess,
        RolePermission,
        User,
        UserExtraRole,
    )

    copy = Role(name=name, description=role.description)
    db.add(copy)
    db.flush()
    for pid in sorted(held_ids):
        db.add(RolePermission(role_id=copy.id, permission_id=pid))
    # Cameras go with the people: the copy sees what the role saw.
    for row in db.query(RoleCameraAccess).filter(RoleCameraAccess.role_id == role.id).all():
        db.add(RoleCameraAccess(**{c.name: getattr(row, c.name)
                                   for c in RoleCameraAccess.__table__.columns
                                   if c.name not in ("id", "role_id")}, role_id=copy.id))
    for row in db.query(CameraGroupAccess).filter(CameraGroupAccess.role_id == role.id).all():
        db.add(CameraGroupAccess(**{c.name: getattr(row, c.name)
                                    for c in CameraGroupAccess.__table__.columns
                                    if c.name not in ("id", "role_id")}, role_id=copy.id))
    moved: set[int] = set()
    for user in db.query(User).filter(User.role_id == role.id).all():
        user.role_id = copy.id
        moved.add(user.id)
    for row in db.query(UserExtraRole).filter(UserExtraRole.role_id == role.id).all():
        row.role_id = copy.id
        moved.add(row.user_id)
    # What single sign-on gave each person, so a later sign-in that no
    # longer maps to it takes the copy back, as it would have the role.
    for user in db.query(User).filter(User.sso_role_ids.isnot(None)).all():
        given = [int(r) for r in (user.sso_role_ids or [])]
        if role.id in given:
            user.sso_role_ids = [copy.id if r == role.id else r for r in given]
    _, policy = _get(db, _SINGLE_SESSION_KEY)
    if isinstance(policy, dict) and role.id in [int(r) for r in policy.get("role_ids") or []]:
        policy["role_ids"] = sorted({*(int(r) for r in policy["role_ids"]), copy.id})
        _put(db, _SINGLE_SESSION_KEY, policy)
    return copy, len(moved)


def lock_once(db: Session) -> list[dict]:
    """Run once per site (see the module docstring). Returns what was done
    to each built-in role that had been changed."""
    from models import Permission, RolePermission

    if _get(db, STORE_KEY)[0] is not None:
        return []
    perms = {p.name: p.id for p in db.query(Permission).all()}
    names_by_id = {pid: name for name, pid in perms.items()}
    done: list[dict] = []
    for key in builtin.BUILTIN_KEYS:
        role = builtin.by_key(db, key)
        if role is None:
            continue
        held_ids = {rp.permission_id for rp in
                    db.query(RolePermission).filter(RolePermission.role_id == role.id).all()}
        held = {names_by_id[pid] for pid in held_ids if pid in names_by_id}
        default = builtin.default_permissions(key, perms)
        old_name = role.name
        renamed = old_name != key
        # admin gives full access whatever else it holds.
        changed = key != builtin.ADMIN and held != default
        record: dict = {"key": key, "name": old_name}
        if changed:
            # The built-in role gives up its name first when the copy
            # takes it over.
            if renamed:
                role.name = _free_name(db, key, besides=role.id)
                db.flush()
            copy_name = old_name if renamed else _free_name(db, f"{key} (custom)")
            copy, moved = _copy(db, role, copy_name, held_ids)
            record.update(copy_id=copy.id, copy_name=copy.name, people=moved,
                          added=sorted(default - held), removed=sorted(held - default),
                          sso=_repoint_sso(db, role, copy, old_name))
        elif renamed:
            role.name = _free_name(db, key, besides=role.id)
            record.update(sso=_rename_in_sso_map(db, old_name, role.name))
        role.description = builtin.DESCRIPTIONS[key]
        if held != default:
            db.query(RolePermission).filter(RolePermission.role_id == role.id).delete()
            for name in sorted(default):
                db.add(RolePermission(role_id=role.id, permission_id=perms[name]))
        if changed or renamed:
            record["now"] = role.name
            done.append(record)
    _put(db, STORE_KEY, {"ran_at": datetime.now(UTC).isoformat(), "roles": done})
    db.commit()
    if done:
        from services import api_tokens

        api_tokens.invalidate_caches()
        text = describe(done)
        from services.system_events import record_system_event

        record_system_event(db, event_type=EVENT_TYPE, state="locked", severity="warning",
                            description=text, data={"roles": done})
        log.warning("Built-in roles locked: %s", text)
    return done


def describe(done: list[dict]) -> str:
    """The notice (system events keep 300 characters)."""
    copies = [f"{r['key']} -> \"{r['copy_name']}\" ({r['people']} people)"
              for r in done if r.get("copy_name")]
    renamed = [f"\"{r['name']}\" is {r['key']} again" for r in done if not r.get("copy_name")]
    parts = ["Built-in roles can no longer be changed."]
    if copies:
        parts.append("Changed ones were copied, with their people, so nobody's access "
                     "changed: " + "; ".join(copies) + ".")
    if renamed:
        parts.append("Renamed: " + "; ".join(renamed) + ".")
    text = " ".join(parts)
    return text if len(text) <= 300 else text[:297] + "..."
