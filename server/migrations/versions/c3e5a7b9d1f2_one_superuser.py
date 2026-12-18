# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""one superuser per deployment (#1325, single-superuser plan S1)

Keeps one superuser: active before inactive, then one that finished
first-time setup before one that never did, then the first created (by
creation time, then id). Any other superuser moves to the built-in admin
role (by key, then name, then the first role holding full_access), whose
full_access makes them administrators since S4. Single
sign-on's ``superuser_values`` become role-map entries for the admin role.
What moved is recorded in security_settings (``one_superuser_upgrade``),
added to any earlier record, and announced once at startup
(services.one_superuser.announce_once). Startup runs :func:`consolidate`
too on a database first built by ``create_all``, which skips migrations
(services.one_superuser.ensure_index).

Then a partial unique index makes a second superuser impossible.

Downgrade drops the index only: who was a superuser before is in the
record, not restored.

Revision ID: c3e5a7b9d1f2
Revises: b8d0f2a4c6e8
Create Date: 2026-12-17
"""

import json
from datetime import UTC, datetime
from typing import Any

from alembic import op
from sqlalchemy import text

revision = "c3e5a7b9d1f2"
down_revision = "b8d0f2a4c6e8"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_users_one_superuser"
INDEX_SQL = (f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_NAME} "
             "ON users (is_superuser) WHERE is_superuser")
RECORD_KEY = "one_superuser_upgrade"
OIDC_KEY = "auth.oidc"
ADMIN_ROLE = "admin"


def _first(rows):
    """The superuser to keep: ``rows`` come by creation time then id; an
    active one that finished first-time setup wins, then any active one,
    then the first. An account never claimed is not the one someone uses."""
    return sorted(rows, key=lambda r: (not r["is_active"], not r["password_set"]))[0]


def _admin_role(conn):
    for sql in ("SELECT id FROM roles WHERE key = :k ORDER BY id LIMIT 1",
                "SELECT id FROM roles WHERE name = :k ORDER BY id LIMIT 1"):
        found = conn.execute(text(sql), {"k": ADMIN_ROLE}).scalar()
        if found is not None:
            return found
    # A renamed admin role: the first role that gives full access.
    return conn.execute(text(
        "SELECT rp.role_id FROM role_permissions rp JOIN permissions p "
        "ON p.id = rp.permission_id WHERE p.name = 'full_access' "
        "ORDER BY rp.role_id LIMIT 1")).scalar()


def consolidate(conn) -> dict[str, Any]:
    """Keep one superuser and move the rest to the admin role; map single
    sign-on's superuser values onto the admin role. ``conn`` is a
    SQLAlchemy connection (the migration's). Returns the record it stores
    (empty lists when there was nothing to do)."""
    rows = [dict(r._mapping) for r in conn.execute(text(
        "SELECT id, username, is_active, password_set, role_id FROM users WHERE is_superuser "
        "ORDER BY created_at IS NULL, created_at, id"))]
    admin_role = _admin_role(conn)
    moved: list[dict[str, Any]] = []
    if len(rows) > 1:
        keep = _first(rows)
        for r in rows:
            if r["id"] == keep["id"]:
                continue
            role_id = admin_role if admin_role is not None else r["role_id"]
            conn.execute(text("UPDATE users SET is_superuser = :f, role_id = :role WHERE id = :id"),
                         {"f": False, "role": role_id, "id": r["id"]})
            moved.append({"id": r["id"], "username": r["username"],
                          "role_id_before": r["role_id"], "role_id": role_id,
                          "admin": admin_role is not None})
    mapped = _map_sso_values(conn)
    record = {"at": datetime.now(UTC).isoformat(), "moved": moved,
              "sso_values_mapped": mapped, "announced": not (moved or mapped)}
    earlier = _load(conn, RECORD_KEY)
    if isinstance(earlier, dict):
        # A second run (downgrade, then upgrade) adds to the first; who was
        # a superuser before is only in this record.
        record = {**earlier, "moved": (earlier.get("moved") or []) + moved,
                  "sso_values_mapped": (earlier.get("sso_values_mapped") or []) + mapped,
                  "announced": bool(earlier.get("announced")) and not (moved or mapped)}
        if moved or mapped:
            record["at"] = datetime.now(UTC).isoformat()
    _store(conn, RECORD_KEY, record)
    return record


def _load(conn, key: str):
    raw = conn.execute(text("SELECT json_value FROM security_settings WHERE key = :k"),
                       {"k": key}).scalar()
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _map_sso_values(conn) -> list[str]:
    """``superuser_values`` become ``role_map`` entries for the admin role;
    a value the role map already maps keeps its mapping."""
    cfg = _load(conn, OIDC_KEY)
    if not isinstance(cfg, dict) or "superuser_values" not in cfg:
        return []
    values = [str(v) for v in (cfg.pop("superuser_values") or []) if str(v).strip()]
    role_map = cfg.get("role_map") if isinstance(cfg.get("role_map"), dict) else {}
    mapped = []
    for v in values:
        if v not in role_map:
            role_map[v] = ADMIN_ROLE
            mapped.append(v)
    cfg["role_map"] = role_map
    _store(conn, OIDC_KEY, cfg)
    return mapped


def _store(conn, key: str, value: Any) -> None:
    payload = json.dumps(value)
    if conn.execute(text("SELECT 1 FROM security_settings WHERE key = :k"), {"k": key}).scalar():
        conn.execute(text("UPDATE security_settings SET json_value = :v WHERE key = :k"),
                     {"k": key, "v": payload})
    else:
        conn.execute(text("INSERT INTO security_settings (key, json_value) VALUES (:k, :v)"),
                     {"k": key, "v": payload})


def upgrade() -> None:
    conn = op.get_bind()
    consolidate(conn)
    conn.execute(text(INDEX_SQL))


def downgrade() -> None:
    op.get_bind().execute(text(f"DROP INDEX IF EXISTS {INDEX_NAME}"))
