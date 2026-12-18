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

"""
User service for business logic operations.
Handles user creation, updates, authentication, and management.
"""

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, select, update
from sqlalchemy.orm import Session

from core.auth import get_password_hash, verify_password
from models import PasswordPolicy, Role, User
from schemas import UserCreate, UserUpdate
from services import password_lifecycle

# Rows that belong to the account itself, through their ``user_id``, and mean
# nothing without it: removed with the account rather than blocking its
# permanent deletion (#1338). Its second factors, its sign-ins, its password
# history, the access it was given (extra roles, per-user permissions, camera
# grants, camera-group access). Records that must outlive the account, or
# that someone has to look at first (cameras it owns, its API tokens, cloud
# credentials, inference jobs), still block it.
ACCOUNT_OWNED_TABLES = (
    "user_mfa_factors", "user_recovery_codes", "user_sessions", "password_history",
    "user_extra_roles", "user_permission_overrides", "camera_permissions",
    "camera_group_access",
)


#: Usernames no new account may take, besides those already in use. The
#: answer for both is the same, so "can't be used" does not prove that a
#: hidden account (the system administrator, services.owner) has the name:
#: these are the names it is most often given.
RESERVED_USERNAMES = frozenset({
    "admin", "administrator", "root", "superuser", "system", "owner",
    "sysadmin", "opennvr",
})
USERNAME_UNAVAILABLE = "That username can't be used. Choose another."
EMAIL_UNAVAILABLE = "That e-mail address can't be used. Choose another."


def _username_unavailable(db: Session, username: str) -> bool:
    if username.strip().lower() in RESERVED_USERNAMES:
        return True
    return db.query(User).filter(User.username == username).first() is not None


class UserService:
    """Service class for user-related operations."""

    @staticmethod
    def create_user(db: Session, user_create: UserCreate) -> User:
        """Create a new user."""
        if _username_unavailable(db, user_create.username):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=USERNAME_UNAVAILABLE,
            )
        if db.query(User).filter(User.email == user_create.email).first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=EMAIL_UNAVAILABLE,
            )
        role = db.query(Role).filter(Role.id == user_create.role_id).first()
        if not role:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Role not found"
            )

        try:
            with db.begin_nested():
                # Enforce password policy
                UserService._enforce_password_policy(
                    db, user_create.username, user_create.email, user_create.password
                )

                hashed_password = get_password_hash(user_create.password)
                db_user = User(
                    username=user_create.username,
                    email=user_create.email,
                    hashed_password=hashed_password,
                    password_changed_at=datetime.now(UTC),  # password expiry counts from here
                    first_name=user_create.first_name,
                    last_name=user_create.last_name,
                    is_active=user_create.is_active,
                    password_set=True,  # Normal user creation has password set
                    mfa_enabled=False,  # User enrolls TOTP at first login (MFA wall)
                    role_id=user_create.role_id,
                    is_superuser=False,  # one per site, made at first-time setup
                )
                db.add(db_user)
                db.flush()

            db.commit()
            db.refresh(db_user)
            return db_user
        except Exception as e:
            db.rollback()
            raise e

    @staticmethod
    def get_user_by_id(db: Session, user_id: int) -> User | None:
        return db.query(User).filter(User.id == user_id).first()

    @staticmethod
    def get_user_by_username(db: Session, username: str) -> User | None:
        return db.query(User).filter(User.username == username).first()

    @staticmethod
    def get_user_by_email(db: Session, email: str) -> User | None:
        return db.query(User).filter(User.email == email).first()

    @staticmethod
    def get_users(
        db: Session,
        skip: int = 0,
        limit: int = 100,
        active_only: bool = True,
        is_active: bool | None = None,
        q: str = None,
        viewer=None,
    ) -> list[User]:
        from services import owner

        query = owner.visible_users(db.query(User), viewer)
        if is_active is not None:
            query = query.filter(User.is_active == is_active)
        elif active_only:
            query = query.filter(User.is_active == True)
        if q:
            search_term = f"%{q}%"
            query = query.filter(
                (User.username.ilike(search_term)) | (User.email.ilike(search_term))
            )
        return query.offset(skip).limit(limit).all()

    @staticmethod
    def count_users(
        db: Session,
        active_only: bool = True,
        is_active: bool | None = None,
        q: str = None,
        viewer=None,
    ) -> int:
        from services import owner

        query = owner.visible_users(db.query(User), viewer)
        if is_active is not None:
            query = query.filter(User.is_active == is_active)
        elif active_only:
            query = query.filter(User.is_active == True)
        if q:
            search_term = f"%{q}%"
            query = query.filter(
                (User.username.ilike(search_term)) | (User.email.ilike(search_term))
            )
        return query.count()

    @staticmethod
    def update_user(db: Session, user_id: int, user_update: UserUpdate) -> User | None:
        try:
            with db.begin_nested():
                db_user = db.query(User).filter(User.id == user_id).first()
                if not db_user:
                    return None
                if user_update.username and user_update.username != db_user.username:
                    if _username_unavailable(db, user_update.username):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=USERNAME_UNAVAILABLE,
                        )
                if user_update.email and user_update.email != db_user.email:
                    if db.query(User).filter(User.email == user_update.email).first():
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=EMAIL_UNAVAILABLE,
                        )
                if user_update.role_id:
                    role = db.query(Role).filter(Role.id == user_update.role_id).first()
                    if not role:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Role not found",
                        )
                update_data = user_update.dict(exclude_unset=True)
                # If password present in update (not in current schema, but future-proof), enforce policy
                new_password = update_data.pop("password", None)
                if new_password:
                    UserService._enforce_password_policy(
                        db, db_user.username, db_user.email, new_password
                    )
                    password_lifecycle.set_password(db, db_user, new_password)
                    db_user.token_version = int(db_user.token_version or 0) + 1   # old sessions end
                if update_data.get("role_id") and update_data["role_id"] != db_user.role_id:
                    # End dates follow the roles, whichever one is main (#1334).
                    from services.access_expiry import carry_role_end_dates

                    carry_role_end_dates(db, db_user, update_data["role_id"])
                for field, value in update_data.items():
                    setattr(db_user, field, value)
                db.flush()

            db.commit()
            db.refresh(db_user)
            return db_user
        except Exception as e:
            db.rollback()
            raise e

    @staticmethod
    def delete_user(db: Session, user_id: int) -> bool:
        db_user = db.query(User).filter(User.id == user_id).first()
        if not db_user:
            return False
        db_user.is_active = False
        db.commit()
        return True

    @staticmethod
    def permanently_delete_user(db: Session, user_id: int) -> list[str] | None:
        """Delete a user only when no required records still reference them.

        Nullable references are cleared so historical records, including audit
        logs, remain available without retaining a foreign key to the deleted
        account. Returns the required-reference table names when blocked, or
        None when the user does not exist; an empty list means success.
        """
        db_user = db.query(User).filter(User.id == user_id).first()
        if not db_user:
            return None

        nullable_references = []
        blocking_tables = set()
        for table in User.__table__.metadata.tables.values():
            if table is User.__table__:
                continue
            for column in table.columns:
                # Only the owning column is skipped: another user's row in an
                # owned table can still name this one (its ``created_by``).
                if table.name in ACCOUNT_OWNED_TABLES and column.name == "user_id":
                    continue
                if not any(
                    foreign_key.column.table is User.__table__
                    and foreign_key.column.name == "id"
                    for foreign_key in column.foreign_keys
                ):
                    continue
                has_reference = db.execute(
                    select(column).where(column == user_id).limit(1)
                ).first()
                if not has_reference:
                    continue
                if column.nullable:
                    nullable_references.append(column)
                else:
                    blocking_tables.add(table.name)

        if blocking_tables:
            return sorted(blocking_tables)

        try:
            # The account's own rows go with it (most foreign keys cascade
            # too; this also covers backends that don't enforce them). First,
            # so a nullable column of one of them is not set to NULL: a
            # camera-group access row with neither a role nor a user would
            # be left behind.
            for name in ACCOUNT_OWNED_TABLES:
                table = User.__table__.metadata.tables.get(name)
                if table is not None:
                    db.execute(delete(table).where(table.c.user_id == user_id))
            for column in nullable_references:
                db.execute(
                    update(column.table)
                    .where(column == user_id)
                    .values({column.name: None})
                )
            db.delete(db_user)
            db.commit()
            return []
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def authenticate_user(db: Session, username: str, password: str) -> User | None:
        user = (
            db.query(User)
            .filter(and_(User.username == username, User.is_active == True))
            .first()
        )
        if not user:
            return None
        if not verify_password(password, user.hashed_password):
            return None
        return user

    @staticmethod
    def change_password(
        db: Session, user_id: int, current_password: str, new_password: str
    ) -> bool:
        try:
            with db.begin_nested():
                db_user = db.query(User).filter(User.id == user_id).first()
                if not db_user:
                    return False
                if not verify_password(current_password, db_user.hashed_password):
                    return False
                # Enforce password policy
                UserService._enforce_password_policy(
                    db, db_user.username, db_user.email, new_password
                )
                password_lifecycle.set_password(db, db_user, new_password)
                db.flush()

            db.commit()
            return True
        except Exception as e:
            db.rollback()
            raise e

    @staticmethod
    def _enforce_password_policy(
        db: Session, username: str, email: str, password: str
    ) -> None:
        """Validate password against policy; raise HTTPException on failure."""
        policy = db.query(PasswordPolicy).first()
        # Defaults if not set
        if not policy:
            policy = PasswordPolicy()
            db.add(policy)
            db.flush()
            db.refresh(policy)

        pwd = password or ""

        # 1. Minimum Length
        if len(pwd) < (policy.min_length or 0):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Password must be at least {policy.min_length} characters",
            )

        # 2. Common Password Check (Simple Dictionary)
        common_passwords = {
            "password",
            "12345678",
            "123456789",
            "123456",
            "qwerty",
            "admin",
            "welcome",
            "login",
            "changeme",
            "monitor",
            "camera",
            "security",
            "opennvr",
            "nvr",
        }
        if pwd.lower() in common_passwords or pwd.lower() in [
            "12345678",
            "password123",
        ]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password is too common/weak",
            )

        # 3. Username/Email Check
        if policy.disallow_username_email:
            low = pwd.lower()
            if username and username.lower() in low:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Password must not contain the username",
                )
            if email and email.split("@")[0].lower() in low:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Password must not contain the email local part",
                )

        # 4. Passphrase Exception (Long passwords can skip complexity checks)
        # If passphrase is enabled and checks met, we return success immediately
        if policy.passphrase_enabled and len(pwd) >= (
            policy.passphrase_min_length or 0
        ):
            return

        # 5. Complexity (Character Classes)
        classes = 0
        if any(c.islower() for c in pwd):
            classes += 1
        if any(c.isupper() for c in pwd):
            classes += 1
        if any(c.isdigit() for c in pwd):
            classes += 1
        if any(not c.isalnum() for c in pwd):
            classes += 1

        if classes < (policy.min_classes or 1):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Password must include at least {policy.min_classes} of: lowercase, uppercase, number, special",
            )
