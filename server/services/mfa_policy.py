# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""The site's two-step sign-in policy: who must have a second factor.

``required``  every local account (the default, and the behaviour before
              the policy existed)
``admins``    superusers only; other accounts sign in with a password
``optional``  nobody; an account may still choose to have one

Single sign-on accounts are outside it: their identity provider owns MFA.

The policy decides who *must* enrol. It never lets an account that has an
authenticator sign in without its code.

Every authenticated request asks (the enrolment wall), so the value is held
for a few seconds per database. Core runs one server process, so a change
clears it everywhere at once.
"""

from __future__ import annotations

import time

from sqlalchemy.orm import Session

from models import PasswordPolicy, User

POLICIES = ("required", "admins", "optional")
DEFAULT_POLICY = "required"
_TTL_SECONDS = 5.0

# Keyed by the engine, so tests on separate databases never see each other.
_cache: dict[int, tuple[float, str]] = {}


def _key(db: Session) -> int:
    return id(db.get_bind())


def get_policy(db: Session) -> str:
    key = _key(db)
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < _TTL_SECONDS:
        return hit[1]
    row = db.query(PasswordPolicy.mfa_policy).first()
    value = row[0] if row and row[0] in POLICIES else DEFAULT_POLICY
    _cache[key] = (now, value)
    return value


def set_policy(db: Session, value: str) -> str:
    """Store the policy (creating the policy row if the site has none).
    Returns the previous value. Commits."""
    if value not in POLICIES:
        raise ValueError(f"unknown two-step sign-in policy: {value!r}")
    previous = get_policy(db)
    row = db.query(PasswordPolicy).first()
    if row is None:
        row = PasswordPolicy()
        db.add(row)
    row.mfa_policy = value
    db.commit()
    clear_cache()
    return previous


def accounts_without_mfa(db: Session) -> int:
    """Active local accounts that have no second factor."""
    return (db.query(User.id)
            .filter(User.is_active.is_(True), User.mfa_enabled.is_(False),
                    (User.auth_provider.is_(None)) | (User.auth_provider != "oidc"))
            .count())


def clear_cache() -> None:
    _cache.clear()


def is_sso(user: User) -> bool:
    return (getattr(user, "auth_provider", None) or "local") == "oidc"


def mfa_required_for(db: Session | None, user: User) -> bool:
    """Whether this account must have a second factor on this site.

    The system administrator always must, whatever the policy: an
    administrator who sets the policy to ``optional`` cannot weaken the one
    account that holds everything (docs/design/single-superuser-plan.md, D4)."""
    if is_sso(user):
        return False
    if getattr(user, "is_superuser", False) is True:
        return True
    policy = get_policy(db) if db is not None else DEFAULT_POLICY
    if policy == "required":
        return True
    if policy == "admins":
        from services.owner import is_admin

        return is_admin(user)
    return False
