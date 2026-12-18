# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Enforcement migrations: what an upgrade gives or takes when OpenNVR starts
enforcing a permission, recorded so it can be listed and undone.

When a route moves from "any signed-in user" (or "superuser only") to a
permission, the people who used it yesterday must not lose it silently,
and a permission that becomes real power must not reach roles that only
held its name. Each such change ships with one :class:`EnforcementMigration`
in :data:`MIGRATIONS`, which runs once per id on startup
(services.permission_upgrade, after the new permissions are seeded):

* **sources** (any of): every role holding a source permission gets the
  target; a user with an *allow* override on a source gets an allow
  override on the target. A *deny* override on a source gives nothing:
  that user did not have it.
* **users**: a function naming users who get an allow override on the
  target, for rights that came from somewhere other than a permission
  (a ``can_manage`` camera grant, say).
* **strip**: the target is taken from every role except the built-in
  admin role. For a name that was superuser-only and now gives real
  power: a role that held the name held nothing with it until now.
* **announce**: nothing is changed, but every role (except admin) and
  every allow override holding the target is recorded, because the
  target now reaches more than it did. Undoing such a record takes the
  permission away from that role or user. For a name that already meant
  something (``settings.manage`` gated site mode) and now gates more, where
  a strip would take away what it already gave.

Every grant and strip is recorded (``security_settings``, one row per
site) with who it reached. A system event names the migration and how
many changes it made; ``GET /permissions/enforcement-migrations`` lists
them and ``POST .../{id}/revert`` undoes one change or all of them.
Undo removes only what the migration added (or puts back what it took),
and only while it is still as the migration left it.

The first enforcement (live.view / recordings.view / alerts.view, #1155)
predates this and stays in services.permission_enforcement_notice.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from core.logging_config import main_logger as log

EVENT_TYPE = "permission_migrated"
_STORE_KEY = "enforcement_migrations"

ROLE_GRANT = "role_grant"
USER_ALLOW = "user_allow"
ROLE_STRIP = "role_strip"
ROLE_HOLDS = "role_holds"
USER_HOLDS = "user_holds"


@dataclass(frozen=True)
class EnforcementMigration:
    """One enforcement's upgrade step. ``id`` is permanent: it is how a site
    knows the step ran. ``what`` completes "now needed to …" in the notice."""

    id: str
    permission: str
    what: str
    sources: tuple[str, ...] = ()
    users: Callable[[Session], Iterable[int]] | None = field(default=None, compare=False)
    strip: bool = False
    announce: bool = False


#: Shipped with the PR that enforces each permission, in the order they ran.
MIGRATIONS: tuple[EnforcementMigration, ...] = (
    # P3 settings: WebRTC, media source and uplink settings were
    # superuser-only, window layout was any signed-in user's to change.
    # Holders of settings.view now read them (secrets masked) and holders of
    # settings.manage change them; the window layout needs settings.manage.
    EnforcementMigration(
        id="p3-settings-view", permission="settings.view",
        what="see WebRTC, media source and uplink settings", announce=True),
    EnforcementMigration(
        id="p3-settings-manage", permission="settings.manage",
        what="change WebRTC, media source, uplink and Live View layout settings",
        announce=True),
    # P3 network: camera LAN, firewall rules and the device firewall were
    # superuser-only, the intrusion-detection logs any signed-in user's.
    # network.view (Operator holds it) now reads them. network.manage gated
    # nothing until now, so it is taken from every role but admin (with a
    # one-click restore) rather than reaching roles that carried it idle.
    EnforcementMigration(
        id="p3-network-view", permission="network.view",
        what="see the camera LAN, firewall rules, the device firewall and "
             "intrusion-detection logs", announce=True),
    EnforcementMigration(
        id="p3-network-manage", permission="network.manage",
        what="change the camera LAN, firewall rules and the device firewall", strip=True),
    # Audit area: both names gated pages in the dashboard only; the audit log
    # and the access log were superuser-only, and most compliance reports
    # any signed-in user's. Holders get the data their page showed them, so
    # nothing is taken: the notice names them, each one-click undoable.
    EnforcementMigration(
        id="p3-audit-view", permission="audit.view",
        what="read the audit log and the camera access log", announce=True),
    EnforcementMigration(
        id="p3-compliance-view", permission="compliance.view",
        what="see and export compliance reports for their cameras", announce=True),
    # Recordings area: the name gated nothing, so it is taken from idle roles.
    EnforcementMigration(
        id="p3-recordings-manage", permission="recordings.manage",
        what="change the recording schedule, storage and retention, and attach "
             "orphaned footage", strip=True),
    # AI area: ai.manage already approved adapter permissions; it now also
    # sets the tier-0 gate, which was superuser-only. ai.view needs nothing:
    # the reads it now gates were every signed-in user's.
    EnforcementMigration(
        id="p3-ai-manage", permission="ai.manage",
        what="turn the tier-0 detection gate on or off", announce=True),
    # Apps area: app actions were any signed-in user's (camera actions also
    # needed the camera's manage right). Roles that manage cameras keep them;
    # everyone else loses camera-less actions (D11).
    EnforcementMigration(
        id="p3-apps-actions", permission="apps.actions",
        what="trigger app actions", sources=("cameras.manage",)),
    # Cloud area: cloud.view gated the Cloud page; cloud.manage gated nothing
    # and now writes cloud credentials, so idle roles lose it.
    EnforcementMigration(
        id="p3-cloud-view", permission="cloud.view",
        what="see cloud streaming, cloud recording and cloud upload settings",
        announce=True),
    EnforcementMigration(
        id="p3-cloud-manage", permission="cloud.manage",
        what="change cloud settings and credentials, and use cloud AI providers",
        strip=True),
    # Integrations area: the same split as cloud.
    EnforcementMigration(
        id="p3-integrations-view", permission="integrations.view",
        what="see integrations (MQTT, webhooks and the rest), secrets masked",
        announce=True),
    EnforcementMigration(
        id="p3-integrations-manage", permission="integrations.manage",
        what="add, change, test and remove integrations", strip=True),
    # Firmware (host OS updates): firmware.view gated the Firmware and
    # Updates pages; firmware.manage gated nothing and now applies updates.
    EnforcementMigration(
        id="p3-firmware-view", permission="firmware.view",
        what="see the host system, its pending OS updates and the auto-update policy",
        announce=True),
    EnforcementMigration(
        id="p3-firmware-manage", permission="firmware.manage",
        what="apply host OS updates and set the auto-update policy", strip=True),
    # cameras.view for people: listing and reading cameras (still only the
    # ones a person is granted) took no permission. Everyone who watches,
    # plays back or answers alarms keeps it.
    EnforcementMigration(
        id="p3-cameras-view", permission="cameras.view",
        what="list and read the cameras they are granted",
        sources=("live.view", "recordings.view", "alerts.view", "cameras.manage")),
    # Alarm policy: ring modes, call/SMS/webhook actions and test alarms were
    # superuser-only. alerts.manage already let API tokens acknowledge, so
    # nothing is taken: the notice names who now sets the policy.
    EnforcementMigration(
        id="alerts-manage-policy", permission="alerts.manage",
        what="change alarm actions (call, SMS, webhook) and how the site rings, "
             "and fire test alarms", announce=True),
    # Customer Keys (BYOK): byok.manage showed the page and gated nothing on
    # the server. It now sets the media server's TLS private key, which was
    # superuser-only, so it is taken from every role but admin (with a
    # one-click restore) rather than reaching roles that carried it idle.
    EnforcementMigration(
        id="byok-manage-keys", permission="byok.manage",
        what="set the media server's TLS certificate and private key (Customer Keys)",
        strip=True),
    # Camera discovery: onvif.discover let a user probe a device nobody had
    # registered; the subnet sweep, its plan and the host agent's probe were
    # superuser-only. Operator holds it with cameras.manage, so nothing is
    # taken: the notice names who now scans, each one-click undoable.
    EnforcementMigration(
        id="onvif-discover-scan", permission="onvif.discover",
        what="scan the network for cameras in the Add Camera dialog", announce=True),
    # One hidden superuser (single-superuser plan, S4): full_access used to
    # give every permission but no superuser-only page, and no user
    # administration while delegation was off. It now makes its holders
    # administrators: every superuser-only page but the mail settings, and
    # every user but themselves and the system administrator. Roles holding
    # it are named, each one-click undoable.
    EnforcementMigration(
        id="full-access-admins", permission="full_access",
        what="administer the site: every settings page but mail, and every "
             "other user, whether delegated administration is on or not",
        announce=True),
)


# ── storage ────────────────────────────────────────────────────────────


def _load(db: Session) -> dict:
    from models import SecuritySetting

    row = db.query(SecuritySetting).filter(SecuritySetting.key == _STORE_KEY).first()
    if row is None or not row.json_value:
        return {}
    try:
        data = json.loads(row.json_value)
    except ValueError:
        log.warning("Enforcement migration record unreadable; treating as empty")
        return {}
    return data if isinstance(data, dict) else {}


def _save(db: Session, data: dict) -> None:
    from models import SecuritySetting

    row = db.query(SecuritySetting).filter(SecuritySetting.key == _STORE_KEY).first()
    if row is None:
        db.add(SecuritySetting(key=_STORE_KEY, json_value=json.dumps(data)))
    else:
        row.json_value = json.dumps(data)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ── running ────────────────────────────────────────────────────────────


def _role_ids_holding(db: Session, names: Iterable[str]) -> set[int]:
    from models import Permission, RolePermission

    names = tuple(names)
    if not names:
        return set()
    return {rid for (rid,) in db.query(RolePermission.role_id)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .filter(Permission.name.in_(names)).all()}


def _apply(db: Session, m: EnforcementMigration, target) -> list[dict]:
    """Make the changes for ``m``; return the change records (not yet
    committed)."""
    from core.roles import ADMIN
    from models import Role, RolePermission, User, UserPermissionOverride

    changes: list[dict] = []
    roles = {r.id: r for r in db.query(Role).all()}

    if m.strip:
        for rp in (db.query(RolePermission)
                   .filter(RolePermission.permission_id == target.id).all()):
            role = roles.get(rp.role_id)
            if role is None or getattr(role, "key", None) == ADMIN:
                continue
            db.delete(rp)
            changes.append({"kind": ROLE_STRIP, "role_id": role.id, "role": role.name})

    holding = _role_ids_holding(db, (m.permission,))
    if m.announce:
        for rid in sorted(holding):
            role = roles.get(rid)
            if role is None or getattr(role, "key", None) == ADMIN:
                continue
            changes.append({"kind": ROLE_HOLDS, "role_id": rid, "role": role.name})
        for _override, user in (db.query(UserPermissionOverride, User)
                         .join(User, User.id == UserPermissionOverride.user_id)
                         .filter(UserPermissionOverride.permission_id == target.id,
                                 UserPermissionOverride.allow == True)  # noqa: E712
                         .order_by(User.id).all()):
            changes.append({"kind": USER_HOLDS, "user_id": user.id, "user": user.username})
    for rid in sorted(_role_ids_holding(db, m.sources) - holding):
        role = roles.get(rid)
        if role is None:
            continue
        db.add(RolePermission(role_id=rid, permission_id=target.id))
        holding.add(rid)
        changes.append({"kind": ROLE_GRANT, "role_id": rid, "role": role.name})
    db.flush()

    # Per user: allow overrides on a source, then the migration's own list.
    wanted: set[int] = set()
    if m.sources:
        from models import Permission

        wanted |= {uid for (uid,) in db.query(UserPermissionOverride.user_id)
                   .join(Permission, Permission.id == UserPermissionOverride.permission_id)
                   .filter(Permission.name.in_(m.sources),
                           UserPermissionOverride.allow == True).all()}  # noqa: E712
    if m.users is not None:
        wanted |= {int(u) for u in m.users(db)}
    if wanted:
        set_on_target = {uid for (uid,) in db.query(UserPermissionOverride.user_id)
                         .filter(UserPermissionOverride.permission_id == target.id).all()}
        users = db.query(User).filter(User.id.in_(sorted(wanted))).all()
        for user in sorted(users, key=lambda u: u.id):
            if user.is_superuser or user.id in set_on_target:
                # A superuser needs nothing; an override already set on the
                # target (allow or deny) is an administrator's decision.
                continue
            if user.role_id in holding:
                continue  # the role gives it now
            db.add(UserPermissionOverride(user_id=user.id, permission_id=target.id, allow=True))
            changes.append({"kind": USER_ALLOW, "user_id": user.id, "user": user.username})
    db.flush()
    for n, change in enumerate(changes):
        change["n"] = n
        change["permission"] = m.permission
    return changes


def describe(m: EnforcementMigration, changes: list[dict]) -> str:
    """The notice text (system events keep 300 characters)."""
    granted = sorted({c["role"] for c in changes if c["kind"] == ROLE_GRANT})
    allowed = sum(1 for c in changes if c["kind"] == USER_ALLOW)
    stripped = sorted({c["role"] for c in changes if c["kind"] == ROLE_STRIP})
    widened = sorted({c["role"] for c in changes if c["kind"] == ROLE_HOLDS})
    widened_users = sum(1 for c in changes if c["kind"] == USER_HOLDS)
    parts = [f"{m.permission} is now needed to {m.what}."]
    if widened or widened_users:
        who = ", ".join(widened) if widened else ""
        if widened_users:
            who = (who + "; " if who else "") + f"{widened_users} user(s) allowed it directly"
        parts.append(f"Who holds it can now do that too: {who}.")
    if granted:
        parts.append(f"Given to role(s) that used it: {', '.join(granted)}.")
    if allowed:
        parts.append(f"Allowed for {allowed} user(s) who used it.")
    if stripped:
        parts.append(f"Taken from role(s) that held only the name: {', '.join(stripped)}.")
    parts.append("Undo any of this under Access Control.")
    text = " ".join(parts)
    return text if len(text) <= 300 else text[:297] + "..."


def run_pending(db: Session, migrations: Iterable[EnforcementMigration] | None = None) -> list[str]:
    """Run every migration that has not run on this site, in order. Returns
    the ids run. A migration whose permission does not exist yet waits for
    a later start; a failing one is rolled back and retried next start, and
    the ones after it wait (they may build on it)."""
    from models import Permission

    done: list[str] = []
    for m in (MIGRATIONS if migrations is None else tuple(migrations)):
        store = _load(db)
        if m.id in store:
            continue
        target = db.query(Permission).filter(Permission.name == m.permission).first()
        if target is None:
            log.warning("Enforcement migration %s waits: no permission %r yet", m.id, m.permission)
            break
        try:
            changes = _apply(db, m, target)
            store[m.id] = {"permission": m.permission, "what": m.what, "ran_at": _now(),
                           "changes": changes}
            _save(db, store)
            db.commit()
        except Exception:
            log.warning("Enforcement migration %s failed; it runs again next start", m.id,
                        exc_info=True)
            db.rollback()
            break
        done.append(m.id)
        if changes:
            _rbac_changed()
            from services.system_events import record_system_event

            record_system_event(db, event_type=EVENT_TYPE, state=m.id, severity="warning",
                                description=describe(m, changes),
                                data={"migration": m.id, "permission": m.permission,
                                      "changes": len(changes)})
            log.warning("Enforcement migration %s: %s", m.id, describe(m, changes))
        else:
            log.info("Enforcement migration %s: nothing to change", m.id)
    return done


def mark_current(db: Session) -> list[str]:
    """Record every migration as run, with no changes, on a database seeded
    fresh (scripts/init_db.create_initial_data). Its roles already hold
    today's defaults, so there was no yesterday to keep working: run there,
    an announce step listed every seeded permission of the operator role as
    a change, and a new site opened on "Permission changes from the
    upgrade". Returns the ids recorded; ones already recorded are kept."""
    store = _load(db)
    added = [m.id for m in MIGRATIONS if m.id not in store]
    for mid in added:
        m = next(x for x in MIGRATIONS if x.id == mid)
        store[mid] = {"permission": m.permission, "what": m.what, "ran_at": _now(),
                      "changes": [], "fresh_install": True}
    if added:
        _save(db, store)
        db.commit()
    return added


# ── listing and undo ───────────────────────────────────────────────────


def listing(db: Session) -> list[dict]:
    """Every migration that ran here, newest first, with its changes and
    ``what`` the permission now guards (looked up for runs recorded before
    it was stored)."""
    store = _load(db)
    whats = {m.id: m.what for m in MIGRATIONS}
    builtin = _builtin_role_ids(db)
    rows = [{"id": mid, **entry, "what": entry.get("what") or whats.get(mid),
             "changes": [{**c, "built_in": True} if _on_builtin_role(c, builtin) else c
                         for c in (entry.get("changes") or [])]}
            for mid, entry in store.items() if isinstance(entry, dict)]
    return sorted(rows, key=lambda r: str(r.get("ran_at") or ""), reverse=True)


_ROLE_KINDS = (ROLE_GRANT, ROLE_HOLDS, ROLE_STRIP)


def _builtin_role_ids(db: Session) -> set[int]:
    from models import Role

    return {rid for (rid,) in db.query(Role.id).filter(Role.key.isnot(None)).all()}


def _on_builtin_role(change: dict, builtin: set[int]) -> bool:
    """A change to a built-in role, which is not undone: nobody changes a
    built-in role (core.roles). Its holders were moved to a copy of it
    when the roles were locked (services.builtin_roles_lock) if it had
    been changed from its defaults."""
    return change.get("kind") in _ROLE_KINDS and change.get("role_id") in builtin


class BuiltInRole(ValueError):
    pass


class NotFound(LookupError):
    pass


def _undo_one(db: Session, change: dict, target) -> bool:
    """Undo one change if it is still as the migration left it."""
    from models import RolePermission, UserPermissionOverride

    kind = change.get("kind")
    if kind in (ROLE_GRANT, ROLE_HOLDS):
        rp = (db.query(RolePermission)
              .filter(RolePermission.role_id == change.get("role_id"),
                      RolePermission.permission_id == target.id).first())
        if rp is None:
            return False
        db.delete(rp)
        return True
    if kind in (USER_ALLOW, USER_HOLDS):
        ov = (db.query(UserPermissionOverride)
              .filter(UserPermissionOverride.user_id == change.get("user_id"),
                      UserPermissionOverride.permission_id == target.id).first())
        if ov is None or ov.allow is not True:
            return False
        db.delete(ov)
        return True
    if kind == ROLE_STRIP:
        from models import Role

        if db.query(Role).filter(Role.id == change.get("role_id")).first() is None:
            return False
        exists = (db.query(RolePermission)
                  .filter(RolePermission.role_id == change.get("role_id"),
                          RolePermission.permission_id == target.id).first())
        if exists is None:
            db.add(RolePermission(role_id=change["role_id"], permission_id=target.id))
        return True
    return False


def revert(db: Session, migration_id: str, n: int | None = None, *,
           actor_id: int | None = None) -> list[dict]:
    """Undo change ``n`` of a migration, or every change not yet undone.
    Returns the changes undone (a change that an administrator has since
    altered is left alone and marked as such). A change to a built-in role
    is never undone: undoing all of them passes it over, undoing it alone
    raises :class:`BuiltInRole`. Raises :class:`NotFound`."""
    from models import Permission

    store = _load(db)
    entry = store.get(migration_id)
    if not isinstance(entry, dict):
        raise NotFound(migration_id)
    changes = entry.get("changes") or []
    picked = [c for c in changes if not c.get("reverted_at") and (n is None or c.get("n") == n)]
    if n is not None and not any(c.get("n") == n for c in changes):
        raise NotFound(f"{migration_id}#{n}")
    builtin = _builtin_role_ids(db)
    if n is not None and any(_on_builtin_role(c, builtin) for c in picked):
        raise BuiltInRole(f"{migration_id}#{n}")
    picked = [c for c in picked if not _on_builtin_role(c, builtin)]
    target = db.query(Permission).filter(Permission.name == entry.get("permission")).first()
    undone: list[dict] = []
    for change in picked:
        applied = target is not None and _undo_one(db, change, target)
        change["reverted_at"] = _now()
        change["reverted_by"] = actor_id
        if not applied:
            change["revert_skipped"] = "changed since"
        undone.append(dict(change))
    _save(db, store)
    db.commit()
    if undone:
        _rbac_changed()
    return undone


def _rbac_changed() -> None:
    from services import api_tokens

    api_tokens.invalidate_caches()
