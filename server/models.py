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
SQLAlchemy database models.
Defines the database schema and table structures for the application.
"""

import enum
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false as sa_false,
    text,
    true as sa_true,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from core.config import settings
from core.database import Base
from core.sealed_json import SealedJSON


class Role(Base):
    """Role model for user permissions and access control."""

    __tablename__ = "roles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True, nullable=False, index=True)
    #: The built-in roles' stable key (``admin``, ``operator``, ``viewer``;
    #: core.roles). Code and single sign-on refer to roles by key or id,
    #: never by the display name, which an administrator may change. NULL
    #: for roles an administrator created.
    key = Column(String(32), unique=True, nullable=True, index=True)
    description = Column(Text, nullable=True)
    # Every camera, including ones added later, is the built-in "All
    # cameras" group given to the role (CameraGroupAccess). The old
    # roles.all_cameras_* columns stay in the database for an older core
    # (migration a7c9e1b3d5f8 moved them into the group) but are not read.
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    users = relationship("User", back_populates="role")
    role_permissions = relationship(
        "RolePermission", back_populates="role", cascade="all, delete-orphan"
    )
    permissions = relationship(
        "Permission", secondary="role_permissions", back_populates="roles"
    )


class UserMfaFactor(Base):
    """One second factor of an account: today an authenticator app (TOTP).

    An account may hold several (an old phone and a new one while it
    switches). ``confirmed_at`` NULL is an enrolment in progress: the QR code
    was shown but no code from it has been verified yet; such a row never
    verifies a sign-in. All changes go through services.mfa_service.
    """

    __tablename__ = "user_mfa_factors"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    kind = Column(String(16), nullable=False, default="totp", server_default="totp")
    label = Column(String(64), nullable=False, default="Authenticator",
                   server_default="Authenticator")
    encrypted_secret = Column(String(500), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default=sa_true())
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    # TOTP time step of the last code accepted at sign-in: the same code is
    # never accepted for a second sign-in.
    last_used_step = Column(BigInteger, nullable=True)

    @property
    def secret(self) -> str:
        from utils.encryption import decrypt_value

        return decrypt_value(self.encrypted_secret)


class UserRecoveryCode(Base):
    """A one-time recovery code: signs its account in once when no
    authenticator app is at hand. Only a hash is stored; the codes are shown
    once, when generated. A new set replaces the old one."""

    __tablename__ = "user_recovery_codes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    code_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)


class UserPermissionOverride(Base):
    """One permission set for one user, over their role (#1154): ``allow``
    true grants it, false denies it; no row means the role decides. A deny
    beats the role's ``full_access``. Changes go through
    services.permission_overrides, which is superuser-only and audited."""

    __tablename__ = "user_permission_overrides"
    __table_args__ = (
        UniqueConstraint("user_id", "permission_id", name="uq_user_permission_override"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    permission_id = Column(Integer, ForeignKey("permissions.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    allow = Column(Boolean, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # RBAC P6-4: when this ends (UTC); services.access_expiry removes it then.
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)

    # Joined: the rule needs the name on every check, never a query each.
    permission = relationship("Permission", lazy="joined")


class PasswordHistory(Base):
    """A password an account used before (#1253), kept as its hash so the
    password policy can refuse it again ("remember the last N"). The current
    password is ``users.hashed_password``, not a row here.
    services.password_lifecycle writes and prunes these."""

    __tablename__ = "password_history"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserExtraRole(Base):
    """A role a user holds besides their primary one (``users.role_id``)
    (#1154 step 6). The user holds every permission of every role they
    have; overrides then apply on top. Changes go through
    services.user_roles, which is superuser-only and audited."""

    __tablename__ = "user_extra_roles"
    __table_args__ = (
        UniqueConstraint("user_id", "role_id", name="uq_user_extra_role"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # RBAC P6-4: when this ends (UTC); services.access_expiry removes it then.
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)


class User(Base):
    """User model for authentication and user management."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(100), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    first_name = Column(String(50), nullable=True)
    last_name = Column(String(50), nullable=True)
    is_active = Column(Boolean, default=True)
    is_superuser = Column(Boolean, default=False)
    password_set = Column(
        Boolean, default=False
    )  # Track if initial password setup is complete
    # True only once the user has enrolled a TOTP secret (/auth/mfa/verify).
    # New accounts start False; the client blocks app access until enrollment
    # completes (MFA wall), so MFA is still mandatory — just set up by the
    # account owner on first login, not assumed at creation.
    mfa_enabled = Column(Boolean, default=False)

    # The account's second factors live in user_mfa_factors (UserMfaFactor).
    # This column is kept equal to the oldest confirmed, enabled factor's
    # ciphertext (NULL when there is none) by services.mfa_service, so an
    # older core started on this database still verifies the right secret.
    # Nothing in this version verifies codes against it.
    encrypted_mfa_secret = Column(String(500), nullable=True)
    # Bumped on every password change or reset; tokens carry it as ``ver``
    # and stop working when it moves, so a reset ends the old sessions.
    token_version = Column(Integer, default=0, nullable=False, server_default="0")
    # When the password was last set (#1253): the password policy's expiry
    # counts from here. NULL for an account made before it existed until the
    # migration fills it in (with the upgrade time, so nothing expires at
    # once). services.password_lifecycle sets it.
    password_changed_at = Column(DateTime(timezone=True), nullable=True)
    # Retired (#1148 -> the alerts.sound permission, #1154 step 5): read
    # once on upgrade to carry silenced accounts over as deny overrides
    # (services/alarm_sound); dropped in a later release. Not read otherwise.
    alarm_sound_column = Column("alarm_sound_enabled", Boolean, default=True,
                                nullable=False, server_default=sa_true())

    @property
    def alarm_sound_enabled(self) -> bool:
        """Whether this account's dashboard plays alarm sounds: it holds
        alerts.sound. Set through services.alarm_sound.set_alarm_sound."""
        from core.permission_rule import holds

        return holds(self, "alerts.sound")
    # "local" (NULL) or "oidc": an account that signs in through the
    # site's identity provider has no usable password here and skips the
    # TOTP wall (the provider owns MFA).
    auth_provider = Column(String(16), nullable=True)
    oidc_issuer = Column(String(255), nullable=True)
    oidc_subject = Column(String(255), nullable=True, index=True)

    @property
    def sso_linked(self) -> bool:
        """Linked to the site's identity provider: signs in through it, and
        a role map there may replace this account's role at each sign-in."""
        return self.oidc_subject is not None

    @property
    def mfa_factor_count(self) -> int:
        """How many working authenticators the account has (confirmed and
        enabled). Read for the users list; changes go through mfa_service."""
        from sqlalchemy.orm import object_session

        db = object_session(self)
        if db is None or self.id is None:
            return 0
        n = (db.query(UserMfaFactor.id)
             .filter(UserMfaFactor.user_id == self.id, UserMfaFactor.enabled.is_(True),
                     UserMfaFactor.confirmed_at.isnot(None))
             .count())
        # A secret only in the legacy column (written by an older core) is one.
        return n or (1 if self.mfa_enabled and self.encrypted_mfa_secret else 0)

    @property
    def mfa_required(self) -> bool:
        """Whether the site's two-step sign-in policy requires this account
        to have a second factor (services.mfa_policy)."""
        from sqlalchemy.orm import object_session

        from services.mfa_policy import mfa_required_for

        return mfa_required_for(object_session(self), self)

    @property
    def mfa_secret(self):
        """Return decrypted MFA secret."""
        from utils.encryption import decrypt_value

        if self.encrypted_mfa_secret:
            return decrypt_value(self.encrypted_mfa_secret)
        return None

    @mfa_secret.setter
    def mfa_secret(self, value):
        """Encrypt MFA secret on set."""
        from utils.encryption import encrypt_value

        if value:
            self.encrypted_mfa_secret = encrypt_value(value)
        else:
            self.encrypted_mfa_secret = None

    failed_login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Foreign keys
    role_id = Column(Integer, ForeignKey("roles.id"), nullable=False)

    # Loaded with the user (one query per user load, not per permission
    # check): core.permission_rule reads them on every check.
    permission_overrides = relationship(
        "UserPermissionOverride",
        foreign_keys="UserPermissionOverride.user_id",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # Relationships
    role = relationship("Role", back_populates="users")
    # Roles held besides ``role`` (#1154 step 6), loaded with the user like
    # the overrides: core.permission_rule reads them on every check.
    # Written through services.user_roles only.
    extra_roles = relationship(
        "Role",
        secondary="user_extra_roles",
        primaryjoin="User.id == UserExtraRole.user_id",
        secondaryjoin="Role.id == UserExtraRole.role_id",
        lazy="selectin",
        viewonly=True,
        order_by="Role.name",
    )

    # The link rows, so deleting a user takes them along (as the overrides).
    extra_role_links = relationship(
        "UserExtraRole",
        foreign_keys="UserExtraRole.user_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def extra_role_ids(self) -> list[int]:
        return [r.id for r in self.extra_roles or []]

    @property
    def extra_role_names(self) -> list[str]:
        return [r.name for r in self.extra_roles or []]

    @property
    def permission_override_count(self) -> int:
        """How many per-user permission overrides the account has, for the
        users list (#1154). Read from the overrides loaded with the user."""
        return len(self.permission_overrides or [])

    @property
    def role_name(self) -> str | None:
        """The role's name, for API responses (clients — e.g. the camera
        agent's auth delegation — map permission tiers by NAME; the raw
        role_id would force every client to also read the roles table,
        which is superuser-only)."""
        return self.role.name if self.role is not None else None
    cameras = relationship("Camera", back_populates="owner")
    recordings = relationship("Recording", back_populates="created_by")
    cloud_credentials = relationship("CloudProviderCredential", back_populates="user")
    cloud_models = relationship("CloudProviderModel", back_populates="user")
    quotas = relationship("TenantQuota", back_populates="user")


class IntegrationType(str, enum.Enum):
    WEBHOOK = "webhook"
    SLACK = "slack"
    TEAMS = "teams"
    EMAIL = "email"
    MQTT = "mqtt"
    S3 = "s3"
    SYSLOG = "syslog"
    PROMETHEUS = "prometheus"
    #: Home Assistant's REST API (url + long-lived token): what a workflow's
    #: ``home_assistant`` action calls.
    HOME_ASSISTANT = "home_assistant"
    #: A Telegram bot (token + chat): alerts and workflow messages to a chat.
    TELEGRAM = "telegram"


class Integration(Base):
    """External integration configurations."""

    __tablename__ = "integrations"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    type = Column(SAEnum(IntegrationType), nullable=False)
    enabled = Column(Boolean, default=True)
    # Type-specific settings and event subscriptions. Secret values
    # (broker/SMTP passwords, webhook secrets) are encrypted at rest and
    # masked on the API — core/sealed_json.py.
    config = Column(SealedJSON, nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Camera(Base):
    """Camera model for surveillance camera management."""

    __tablename__ = "cameras"
    __table_args__ = (
        # Note: Removed UniqueConstraint on (name, owner_id) to allow duplicate camera names
        Index("ix_camera_owner", "owner_id"),
        Index("ix_camera_ip", "ip_address"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # Stable identity that survives a DB wipe/rebuild (the numeric id is a
    # sequence that restarts at 1 on a fresh DB). Stamped into each camera's
    # on-disk recordings directory (.camera-identity.json) so footage can
    # never be silently re-attributed to a different camera that later reuses
    # the same numeric id. Nullable at the DB level only so the additive
    # column self-heal can add it to old create_all databases; code always
    # populates it (default here + ensure_camera_uuids at startup).
    uuid = Column(
        String(36),
        nullable=True,
        unique=True,
        index=True,
        default=lambda: str(uuid.uuid4()),
    )
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    ip_address = Column(String(45), nullable=False)
    port = Column(Integer, default=554)  # RTSP streaming port
    # ONVIF/HTTP control port, discovered when the camera is added (Hikvision 80,
    # Secureye/Tiandy 8088, others vary). Persisted so the driver layer never has
    # to re-guess from a fixed list — works for any port on any camera.
    onvif_port = Column(Integer, nullable=True)
    # Control-plane URL scheme for the ONVIF/HTTP API: "http" (default) or
    # "https" for cameras whose control API is TLS-only. Resolved with the port
    # and persisted so a TLS-only device is reached without re-probing.
    control_scheme = Column(String(8), nullable=True)
    username = Column(String(50), nullable=True)
    # password = Column(String(255), nullable=True)  # Legacy plaintext
    encrypted_password = Column(String(500), nullable=True)  # Store encrypted password

    @property
    def password(self):
        """Return decrypted password."""
        from utils.encryption import decrypt_value

        if self.encrypted_password:
            return decrypt_value(self.encrypted_password)
        return None

    @password.setter
    def password(self, value):
        """Encrypt password on set."""
        from utils.encryption import encrypt_value

        if value:
            self.encrypted_password = encrypt_value(value)
        else:
            self.encrypted_password = None

    rtsp_url = Column(String(500), nullable=True)
    # Optional low-res secondary RTSP profile. When set, the camera-agent's
    # live view (AGENT_LIVE_USE_SUBSTREAM) uses it instead of the derived
    # vendor default — covers cameras whose substream path isn't a known
    # Hikvision/Dahua convention.
    substream_url = Column(String(500), nullable=True)
    # How the UI should DISPLAY this camera's picture: NULL (auto-detect),
    # "native", or a "W:H" ratio. Purely a rendering hint — it never reaches
    # MediaMTX and never re-provisions a path. Exists because Dahua-family
    # DVRs (CP Plus "1080N" = 960x1080 for a 16:9 scene) encode anamorphically
    # and signal no aspect ratio at all, so a passthrough player has nothing
    # to correct from. NULL means "detect", which the UI resolves against a
    # table of known anamorphic encoder modes. Nullable so the additive column
    # self-heal can add it to old create_all databases.
    display_aspect_ratio = Column(String(16), nullable=True)
    # Where the video comes from (core/camera_source.py): "rtsp" (MediaMTX
    # pulls rtsp_url) or "publisher" (a webcam publishes into the path —
    # browser WHIP or the host helper). NULL = "rtsp", for every camera from
    # before the column; nullable so the additive self-heal can add it.
    source_type = Column(String(16), nullable=True, default="rtsp")
    # For a webcam fed by the host agent (services/host_agent.py): the
    # agent's stable id of the USB webcam on the OpenNVR machine. NULL for a
    # browser webcam and for every IP camera.
    source_device = Column(String(300), nullable=True)
    # A camera owned by a provider (an installed app or plugin that creates
    # and feeds it, core/camera_source.py): its id, its own reference and a
    # label for lists. NULL for a camera added by hand. Nullable, so the
    # additive self-heal can add them.
    managed_by = Column(String(64), nullable=True)
    external_ref = Column(String(128), nullable=True)
    external_label = Column(String(200), nullable=True)
    # ONVIF/PTZ/settings requests go through the provider (NULL = no).
    control_via_provider = Column(Boolean, nullable=True)
    # The publisher also feeds <path>-sub (NULL = no).
    publisher_substream = Column(Boolean, nullable=True)
    is_active = Column(Boolean, default=True)
    # Tombstone for irreversible soft delete. NULL = live (active or paused);
    # set = camera is in the bin: hidden from every normal list, not editable,
    # never provisioned, recordings viewable only through the bin until
    # retention ages them out. Distinct from is_active, which is a reversible
    # pause. Nullable so the additive column self-heal can add it to old
    # create_all databases.
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    location = Column(String(200), nullable=True)
    vlan = Column(String(50), nullable=True)
    status = Column(String(20), nullable=False, default="unknown")
    # Per-camera capability assignment — the ONE source of truth for
    # "what is this camera for" (docs/design/per-camera-assignment.md).
    # A list of {"skill": "<capability>", "labels": [..]?} entries, e.g.
    # [{"skill": "license_plate_recognition"},
    #  {"skill": "object_detection", "labels": ["person", "truck"]}].
    # Written by the camera settings surface and by an app adopting a
    # camera in its own config; served on the internal camera-agent
    # endpoint to Tier-0 reconcile, the App SDK's cameras_for_skill and
    # the catalog UI.
    # NULL/[] = nothing assigned. That camera is ELIGIBLE for every
    # skill's picker and ADOPTED by none: it keeps streaming, recording
    # and Tier-0 detection, and no app inference runs on it.
    # Nullable so the additive column self-heal can add it to old
    # create_all databases.
    assignments = Column(JSON, nullable=True)
    # Tier-0 object detection on this camera. Off keeps streaming and
    # recording; detect-pipeline just stops analysing it (the camera-agent
    # roster's ``analyze``). NULL = on: nullable so the additive column
    # self-heal can add it, and so every existing camera keeps detecting.
    detection_enabled = Column(Boolean, nullable=True, default=True)
    # Camera audio on or off for everyone (services/camera_audio). Only the
    # sound: video, recording and detection are unaffected. NULL = on, so
    # every existing camera keeps its audio and the additive self-heal can
    # add the column.
    audio_enabled = Column(Boolean, nullable=True, default=True)
    # This camera's overrides of the pipeline's global DETECT_* knobs
    # (services/detection_settings.py): analysis fps, motion gate, spawn
    # score, stationary interval and per-label object filters. NULL / {} =
    # inherit everything. Nullable so the additive column self-heal can
    # add it. Handed to the detect-pipeline as ``detection`` in the
    # camera-agent sources listing.
    detection_settings = Column(JSON, nullable=True)
    # Where detections come from: NULL/'opennvr' (ours; native events are
    # history only), 'camera' (the camera's own analytics become alerts,
    # Tier-0 paused here) or 'both'. See services/native_analytics.py.
    analytics_source = Column(String(8), nullable=True)
    # Optional allowlist of the alert types native events may become.
    native_event_types = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # ONVIF device metadata
    manufacturer = Column(String(100), nullable=True)
    model = Column(String(100), nullable=True)
    firmware_version = Column(String(100), nullable=True)
    serial_number = Column(String(100), nullable=True)
    hardware_id = Column(String(100), nullable=True)

    # Foreign keys
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Relationships
    owner = relationship("User", back_populates="cameras")
    recordings = relationship("Recording", back_populates="camera")
    permissions = relationship(
        "CameraPermission", back_populates="camera", cascade="all, delete-orphan"
    )
    config = relationship(
        "CameraConfig",
        back_populates="camera",
        uselist=False,
        cascade="all, delete-orphan",
    )
    capability = relationship(
        "CameraCapability",
        back_populates="camera",
        uselist=False,
        cascade="all, delete-orphan",
    )


class CameraPermission(Base):
    """Mapping table for user-to-camera permissions."""

    __tablename__ = "camera_permissions"
    __table_args__ = (
        UniqueConstraint("user_id", "camera_id", name="uq_user_camera_perm"),
        Index("ix_perm_user", "user_id"),
        Index("ix_perm_camera", "camera_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False, index=True)
    can_view = Column(Boolean, default=True)
    can_manage = Column(Boolean, default=False)
    # Whether this user may hear the camera's audio (services/camera_audio).
    # Sound only: what they see is unchanged. NULL = yes, so every grant from
    # before the column keeps its audio and the additive self-heal can add it.
    can_hear = Column(Boolean, nullable=True, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # RBAC P6-4: when this ends (UTC); services.access_expiry removes it then.
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)

    # Relationships
    camera = relationship("Camera", back_populates="permissions")


class CameraConfig(Base):
    """Per-camera streaming/recording configuration stored in NVR (OpenNVR Surveillance)."""

    __tablename__ = "camera_configs"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False, unique=True)

    stream_protocol = Column(String(16), nullable=False, default="rtsp")
    source_url = Column(String(500), nullable=True)
    recording_enabled = Column(Boolean, default=False)
    recording_path = Column(String(500), nullable=True)
    # Fallback default for rows created without an explicit value. Reads the
    # configured RECORDING_SEGMENT_SECONDS (default 1h) at insert time, so
    # there is one source of truth — not a separate hardcoded number here.
    recording_segment_seconds = Column(
        Integer, default=lambda: settings.recording_segment_seconds
    )
    webrtc_publisher = Column(Boolean, default=False)
    rtmp_publisher = Column(Boolean, default=False)
    rtsp_transport = Column(String(16), nullable=True)
    extra_options = Column(Text, nullable=True)

    last_provisioned_at = Column(DateTime(timezone=True), nullable=True)

    # V-003: per-camera RTSPS policy (Zenodo 17261761 §3.2 / §4.2 Tier 1).
    #   rtsps_required    — stream service refuses plaintext fallback.
    #   rtsps_preferred   — try RTSPS first, fall back to RTSP. Default.
    #   plaintext_allowed — operator explicitly accepted legacy plaintext
    #                       camera (paper-consistent on the isolated
    #                       camera VLAN; middleware-side TLS still applies).
    # See services/transport_probe_service.py for the probe that informs
    # this value at camera-add time, and routers/cameras.py for the
    # re-probe endpoint.
    transport_security = Column(
        String(20),
        nullable=False,
        default="rtsps_preferred",
        server_default="rtsps_preferred",
    )
    # True iff `transport_security` was set by an explicit operator action
    # (vs probe-driven). A re-probe won't overwrite an operator-set policy
    # unless ?reset_policy=true. See V-003.
    transport_security_operator_set = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    # Latest probe outcome. Decoupled from `transport_security` so the
    # operator's policy choice survives a transient probe failure.
    #   supported       — TLS handshake completed on the probed port.
    #   not_supported   — TLS handshake refused / TCP rejected.
    #   inconclusive    — DNS / timeout / unreachable; informational only.
    #   not_probed      — never probed (migration default for back-fill).
    transport_security_probe_result = Column(
        String(20),
        nullable=False,
        default="not_probed",
        server_default="not_probed",
    )
    transport_security_probed_at = Column(
        DateTime(timezone=True), nullable=True
    )

    # RTSP proxy fields
    proxy_enabled = Column(Boolean, default=False, nullable=False)
    stream_active = Column(Boolean, default=False, nullable=False)
    last_stream_start = Column(DateTime(timezone=True), nullable=True)
    stream_failures = Column(Integer, default=0, nullable=False)
    auto_restart = Column(Boolean, default=True, nullable=False)
    max_restart_attempts = Column(Integer, default=3, nullable=False)

    camera = relationship("Camera", back_populates="config")


class CameraCapability(Base):
    """Cached snapshot of what a camera's device driver can read/drive.

    Populated by a capability probe (services/camera_drivers/capabilities.py)
    that talks to the camera over ONVIF (+ vendor APIs) and records which
    settings areas are supported, the resolved ONVIF service endpoints, and
    refreshed device metadata. The settings UI reads this to render only the
    tabs/controls a given device actually supports. Semantics mirror the
    transport-security probe on CameraConfig (result + probed_at).

    Capability data is an open, nested, per-vendor document, so it lives as
    JSON here rather than as dozens of columns on CameraConfig.
    """

    __tablename__ = "camera_capabilities"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(
        Integer, ForeignKey("cameras.id"), nullable=False, unique=True
    )

    driver_name = Column(String(50), nullable=True)  # onvif | hikvision | ...
    manufacturer = Column(String(100), nullable=True)
    model = Column(String(100), nullable=True)
    firmware_version = Column(String(100), nullable=True)

    onvif_endpoints = Column(JSON, nullable=True)  # {device, media, imaging, ...}
    supported_areas = Column(JSON, nullable=True)  # {imaging: true, ptz: false, ...}
    capabilities = Column(JSON, nullable=True)  # nested detail (ranges/tokens)

    # 'ok' | 'partial' | 'unreachable' | 'error' | 'not_probed'
    probe_result = Column(
        String(20), nullable=False, default="not_probed", server_default="not_probed"
    )
    probed_at = Column(DateTime(timezone=True), nullable=True)
    probe_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    camera = relationship("Camera", back_populates="capability")


class SkillAssignment(Base):
    """RFC-0002 Phase 2: the declarative camera-assignment table.

    Desired state with union semantics (decision 8): one row per
    (skill, camera, **consumer**) claim. A skill runs on the UNION of
    its consumers' cameras; releasing one consumer's row shrinks the
    union, and releasing the last makes the skill dormant (gap 7).

    ``Camera.assignments`` (the JSON column Tier-0 reconcile, the SDK's
    ``cameras_for_skill`` and the internal camera-agent endpoint already
    read) becomes the PROJECTION of this table — recomputed by
    ``services/skill_assignments.py`` on every write, so no existing
    consumer changes to keep working.

    ``skill`` is an open-vocabulary string on purpose (the tasks.yml
    canonical names and app-derived skills both land here; annotate,
    never gate — the per-camera-assignment design rule). ``consumer``
    identifies who wants it: ``operator`` (the camera-settings editor),
    ``app:<id>``, ``agent``. ``params`` is the per-claim narrowing
    (e.g. ``{"labels": [...]}``); claims merge additively in the
    projection.
    """

    __tablename__ = "skill_assignments"
    __table_args__ = (
        Index("uq_skill_assignment", "skill", "camera_id", "consumer",
              unique=True),
        Index("ix_skill_assignments_camera", "camera_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    skill = Column(String(100), nullable=False, index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False)
    consumer = Column(String(100), nullable=False)
    params = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class TimelineEvent(Base):
    """Canonical event & evidence store (RFC-0001 Challenge 1) — one row per
    object VISIT (a Tier-0 track lifecycle), alarm, or app alert.

    The question-shaped store: "who came between 3 and 4pm?" is a range scan
    here, each row carrying its best-frame evidence JPEG (selected at capture
    time — the sharpest look Tier-0 had at the object) and, later, the
    recording anchor and LPR plate text. All producers share this table; apps
    query it instead of keeping private stores."""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_cam_start", "camera_id", "started_at"),
        # The plate aggregations range over WHEN A READ HAPPENED, which is
        # coalesce(observed_at, started_at) (services.timeline_service.
        # SEEN_AT). That expression cannot use the index above — the planner
        # matched camera_id and then filtered the range against every row the
        # camera ever recorded, and this table holds every track, people
        # included. Mirrors ix_events_cam_start so the same queries seek the
        # same way (#451).
        Index("ix_events_cam_seen", "camera_id",
              text("coalesce(observed_at, started_at)")),
        # Search without a camera — "trucks yesterday", fleet-wide — matches
        # a class and then a range. On ix_events_label alone that range is
        # filtered against every row the class ever produced, which for
        # "person" is most of the table (migration c1d2e3f4a5b6).
        Index("ix_events_label_start", "label", "started_at"),
        # The other end of a time window. A visit overlaps [from, to) when it
        # starts before `to` and ENDS at/after `from`, its end being
        # coalesce(ended_at, started_at) (timeline_service.ENDS_AT). Nothing
        # indexed that, and started_at has no lower bound in an overlap
        # query, so every window query scanned the table (#1223). One plain
        # btree serves class, camera and fleet-wide windows alike: the
        # recent end of the range is where the operator asks, and a rare
        # class is already served by ix_events_label. Declared here, not
        # only in the migration, so a fresh install (create_all, then
        # stamp head) gets it too.
        Index("ix_events_end", text("coalesce(ended_at, started_at)")),
        # One visit = one (camera, track, start): ingest retries are
        # idempotent. NULLs (alarm/alert rows) never collide by SQL semantics.
        Index("uq_events_visit", "camera_id", "track_id", "started_at",
              unique=True),
        # NOT DECLARED HERE, deliberately: ix_events_started_brin, a BRIN
        # index on started_at alone, created by migration d3a8b1c5e9f2.
        # It serves the query naming neither a camera nor a class —
        # "everything between 2am and 4am" — which every index above
        # leaves to a scan. BRIN has no SQLite equivalent, and declaring
        # it here would quietly create a BTREE on the test dialect: the
        # most expensive index on the fastest-growing table, measuring
        # something production does not do. If a btree on started_at is
        # ever wanted, it should be added on purpose.
    )

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False)
    source = Column(String(30), nullable=False)        # tier0 | camera | app | adapter
    event_type = Column(String(30), nullable=False)    # track | alarm | alert
    label = Column(String(60), nullable=True, index=True)
    score = Column(Float, nullable=True)
    track_id = Column(String(40), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    recording_ref = Column(String(500), nullable=True)
    evidence_path = Column(String(500), nullable=True, index=True)
    plate_text = Column(String(32), nullable=True)
    # The crop the plate was actually READ from (#382). Multi-frame OCR
    # reads plate-candidate crops, not the visit's vehicle-best frame —
    # the two are anti-correlated by construction (a car is biggest when
    # closest, which is when its plate leaves the crop), so showing
    # evidence_path beside plate_text shows a photo that often does not
    # contain the plate. NULL for rows read from the evidence crop
    # itself, and for every row enriched before this column existed:
    # readers fall back to evidence_path.
    plate_evidence_path = Column(String(500), nullable=True)
    # The WHOLE camera frame the best crop was taken from. evidence_path is
    # framed for the SUBJECT — detection box plus a quarter-box margin —
    # which is precisely what stops it answering "where was this, what else
    # was in shot, was the gate open". Widening that crop would ruin the one
    # thing it is good at, so the scene is a second content-addressed JPEG
    # instead. NULL for rows written before this column and for pipelines
    # running with DETECT_SCENE_EVIDENCE off; readers fall back to
    # evidence_path.
    scene_evidence_path = Column(String(500), nullable=True)
    # The UNCROPPED attempt plate_evidence_path was cut out of: a crop of
    # the vehicle, at the moment its plate was read. Needed because a
    # visit is not always one vehicle — track association merges a
    # departing car with the one arriving behind it, and the visit's
    # best-thumbnail frame is then a DIFFERENT car from the one the
    # plate came off. This image is the only one on the row that is
    # guaranteed to show the car the number belongs to.
    plate_frame_path = Column(String(500), nullable=True)
    # When the plate was SEEN — the capture time of the frame the winning
    # read came from, as opposed to when any part of the platform got
    # round to processing it.
    #
    # started_at cannot answer this. It is the visit's start, and a visit
    # is not always one vehicle: track association merges a departing car
    # with the one arriving behind it, so on a merged track started_at is
    # the moment a DIFFERENT car arrived — the same defect that makes
    # plate_frame_path the only trustworthy image on the row. This column
    # is that image's timestamp, so the picture and the time agree.
    #
    # Why it is not a processing time: OCR latency varies with backlog and
    # track length, so a processing stamp is wrong by an amount that grows
    # exactly when the gate is busiest; it does not scrub to the right
    # second of recording; and re-running the enrichment sweep would
    # restamp history as "now". This value is stable under reprocessing.
    #
    # NULL for non-plate rows, for rows read from the evidence frame
    # (no candidate stamp to inherit), and for every row written before
    # this column existed: readers fall back to started_at.
    observed_at = Column(DateTime(timezone=True), nullable=True)
    payload = Column(JSON, nullable=True)
    # Ids of the CameraZones this visit passed through (HA-109), computed at
    # ingest from the track's path. NULL = not computed (no path sent, or a
    # row from before zones); [] = computed, in no zone.
    zone_ids = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class EventText(Base):
    """The searchable words attached to one visit — what search matches
    "red" or "delivery van" against, since the visit row itself carries a
    class label and a plate, not a description.

    A sidecar, not columns on ``events``, because enrichment is optional,
    arrives later than the visit, and is re-runnable: rewriting a caption
    must not touch the row that alarms and reports point at. Most visits
    never get text, so the cost is paid only by the ones that do. On
    Postgres a GIN index over ``to_tsvector('simple', caption ||
    attributes)`` serves the match; on SQLite (tests) the same query
    degrades to LIKE — see services/search_service.py."""

    __tablename__ = "event_text"

    event_id = Column(
        Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    #: Free description of the frame, from a captioner.
    caption = Column(Text, nullable=True)
    #: Space-joined attribute words ("red van rear-door") from any
    #: enricher that classifies rather than describes.
    attributes = Column(Text, nullable=True)
    #: Which enricher wrote this, so a bad one can be found and re-run.
    source = Column(String(60), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now())


class EventEmbedding(Base):
    """One visit's vector — the sibling of :class:`EventText`.

    Words and vectors are two views of the same enrichment, so they sit
    side by side, keyed the same way, cascading the same way. Search
    fuses them; neither is required for the other to work.

    In the MAIN database, deliberately, not a vector service. Every
    query here is already filtered — this camera, this window, this
    class — and a vector store on the other side of a network call
    cannot see that filter, so it either returns candidates the filter
    then throws away or asks for an id list it has no index on. Frigate
    reached the same conclusion with ``sqlite-vec``. Keeping the vectors
    next to the rows also means one backup, one retention policy, and
    one place a deleted camera's data actually disappears from.

    ``vector`` is float32 little-endian bytes, NORMALISED ON WRITE so
    similarity is a dot product (services/embedding_store.py). A plain
    BLOB rather than a native vector type because OpenNVR has to run
    where pgvector is not installed and where the database is SQLite,
    and a schema that only loads on the better machine is the thing this
    project does not do. An ANN index is an addition on top of this
    column, not a replacement for it.

    ``dim`` and ``model`` are stored rather than assumed: vectors from
    two different adapters are not comparable, and a half-migrated store
    should be diagnosable from the table rather than from the ranking
    looking odd.

    ``kind`` says WHAT was embedded. ``image`` is the visit's evidence
    frame; ``caption`` is the words a captioner wrote about it (plus the
    projected attribute words), put through the same model's text tower.
    Both live in one table, keyed ``(event_id, kind)``, because search
    scopes them identically and a model change must re-embed both — a
    second table would be a second ``stale_rows`` to forget."""

    __tablename__ = "event_embeddings"
    __table_args__ = (
        # "which visits still need embedding" and "re-run everything that
        # came from the old adapter" are both this index.
        Index("ix_event_embeddings_model", "model"),
    )

    event_id = Column(
        Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    #: ``image`` or ``caption`` — see embedding_store.KIND_IMAGE/KIND_CAPTION.
    #: Defaults to ``image`` so every pre-existing row and every caller
    #: written before captions were embedded keeps meaning what it meant.
    kind = Column(String(16), primary_key=True, nullable=False,
                  default="image", server_default="image")
    #: float32 little-endian, unit length. See embedding_store.pack().
    vector = Column(LargeBinary, nullable=False)
    #: Length of the vector. Stored because a mismatch is a
    #: misconfiguration worth naming, not a comparison worth attempting.
    dim = Column(Integer, nullable=False)
    #: Which adapter produced it, for targeted re-runs.
    model = Column(String(120), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now())


class VisitDescriptor(Base):
    """One thing a skill said about one visit.

    ``EventText`` holds words; this holds claims — kind, value, the
    confidence the skill gave it, and which task and adapter produced it.
    Rows rather than columns because the set of claims depends on what is
    registered and healthy in KAI-C when the visit is enriched: a site
    with LPR and a colour classifier writes different kinds from one with
    a captioner, and neither should need a migration.

    Uniqueness is (event, kind, task): re-running a skill replaces what
    IT said, while two different tasks may still disagree — which is
    information about the skills, not a conflict to resolve in the
    schema."""

    __tablename__ = "visit_descriptors"
    __table_args__ = (
        UniqueConstraint("event_id", "kind", "source_task", name="uq_descriptor_claim"),
        Index("ix_descriptor_event", "event_id"),
        # Filtering ("every red van") and counting — how common a value is
        # in this deployment is what decides whether it is weak evidence
        # or nearly an identifier.
        Index("ix_descriptor_kind_value", "kind", "value"),
        # "everything not bound by a timestamp" is a filter a cautious
        # reader applies to the largest table in the store.
        Index("ix_descriptor_binding", "binding"),
    )

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(
        Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    #: colour | vehicle_type | face_id | plate | clothing_top | carrying …
    #: An open vocabulary: a new skill must not need a migration.
    kind = Column(String(40), nullable=False)
    #: Lowercased by the writer, so "Red" and "red" are one value and can
    #: be counted as one.
    value = Column(String(120), nullable=False)
    #: What the skill thought of its own claim — without it a 0.51 guess
    #: weighs the same as a 0.99 read.
    confidence = Column(Float, nullable=True)
    source_task = Column(String(40), nullable=True)
    source_adapter = Column(String(60), nullable=True)
    model_fingerprint = Column(String(120), nullable=True)
    #: How the SUBJECT was determined — which visit this claim is about.
    #: Everything else here qualifies the claim; this qualifies the
    #: binding, and without it a guessed subject is indistinguishable
    #: from a measured one once written down.
    #:
    #:   direct   the producer held the event_id
    #:   window   core matched camera + instant inside the visit's span
    #:   nearest  nothing covered the instant; the closest within a
    #:            bounded tolerance was used — a guess, and named one
    #:
    #: A reader that must not act on a guess filters on this. An
    #: ambiguous instant binds NOTHING rather than picking, so there is
    #: no fourth value for "we chose between two".
    binding = Column(String(16), nullable=False, server_default="direct")
    #: The KAI-C correlation id of the inference behind this claim — the
    #: join back to KAI-C's audit line, and so to the adapter and model
    #: version that made it. It is the difference between a descriptor
    #: being an assertion and being evidence.
    correlation_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class CameraTransition(Base):
    """How long it takes to get from one camera to the next, learned.

    Cross-camera questions ("where did it go after the dock?") are only
    tractable if you know which cameras can follow which, and how long
    that takes. Nobody wants to survey that by hand, and it changes when
    a gate is closed or a camera is re-aimed.

    So it is learned from the journeys the system is already certain
    about: two visits carrying the SAME exact identity — a plate read or
    a recognised face, both of which come from KAI-C adapters — are one
    observed trip from A to B. Those trips give the median and the spread
    that later let an object with NO exact identity be followed: the
    topology says where to look and how long to allow, and the
    descriptors say which candidate fits."""

    __tablename__ = "camera_transitions"
    __table_args__ = (
        UniqueConstraint("from_camera_id", "to_camera_id", name="uq_transition_pair"),
    )

    id = Column(Integer, primary_key=True, index=True)
    from_camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False)
    to_camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False)
    #: How many confirmed trips this edge is built from. A one-sample
    #: edge is a coincidence; the score says so.
    samples = Column(Integer, nullable=False, default=0)
    median_seconds = Column(Float, nullable=True)
    #: The slow tail, so a legitimate dawdle is not scored as impossible.
    p90_seconds = Column(Float, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now())


class CameraEvent(Base):
    """A camera-native alarm (motion / tamper / video-loss / IO) received from
    the device's event stream. History store parallel to AIDetectionResult; the
    live copy is fanned out on the in-process event bus for the dashboard."""

    __tablename__ = "camera_events"
    __table_args__ = (
        Index("ix_camera_event_cam_time", "camera_id", "occurred_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(
        Integer, ForeignKey("cameras.id"), nullable=False, index=True
    )
    event_type = Column(String(50), nullable=False)  # VMD | tamperdetection | ...
    event_state = Column(String(20), nullable=True)  # active | inactive
    description = Column(String(200), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SystemEvent(Base):
    """A host-level alert (disk pressure, CPU/RAM, purge outcome) — history
    store parallel to CameraEvent for events with no camera scope. The live
    copy is fanned out on the in-process event bus as ``system_alert``."""

    __tablename__ = "system_events"
    __table_args__ = (
        Index("ix_system_event_type_time", "event_type", "occurred_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # cpu_high | memory_high | disk_low | disk_pressure_purge |
    # disk_purge_exhausted | disk_stat_error
    event_type = Column(String(50), nullable=False)
    event_state = Column(String(20), nullable=True)  # active | inactive | None
    severity = Column(String(10), nullable=False, default="warning")
    description = Column(String(300), nullable=True)
    data = Column(Text, nullable=True)  # JSON metric snapshot / purge stats
    occurred_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Recording(Base):
    """One recorded segment file — the indexed source of truth for listings.

    Fed by the MediaMTX segment-complete webhook and converged with the
    filesystem by the recording reconciler. ``start_time``/``end_time`` are
    tz-aware UTC derived from the segment filename (never wall-clock at
    webhook receipt). ``(camera_id, file_path)`` is unique so webhook retries
    and reconciler overlap upsert instead of duplicating.
    """

    __tablename__ = "recordings"
    __table_args__ = (
        Index("ix_recordings_camera_start", "camera_id", "start_time"),
        Index("uq_recordings_camera_file", "camera_id", "file_path", unique=True),
        Index("ix_recordings_start_time", "start_time"),
    )

    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=False)
    file_size = Column(Float, nullable=True)
    duration = Column(Float, nullable=True)
    recording_type = Column(String(50), default="motion")
    start_time = Column(DateTime(timezone=True), nullable=False)
    end_time = Column(DateTime(timezone=True), nullable=True)
    is_processed = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # Video codec tag recorded at segment-complete (e.g. 'h264', 'hevc') so
    # playback can pick the H.265 remux path without probing the file.
    codec = Column(String(20), nullable=True)
    # Flagged recordings survive retention (protect_flagged).
    is_flagged = Column(Boolean, nullable=False, default=False, server_default="false")
    # How the row entered the index: 'webhook' | 'reconciler'.
    source = Column(String(10), nullable=True)

    camera_id = Column(Integer, ForeignKey("cameras.id"), nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    camera = relationship("Camera", back_populates="recordings")
    created_by = relationship("User", back_populates="recordings")


class Permission(Base):
    """Permission model representing a granular capability that can be assigned to roles."""

    __tablename__ = "permissions"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    role_permissions = relationship(
        "RolePermission", back_populates="permission", cascade="all, delete-orphan"
    )
    user_overrides = relationship(
        "UserPermissionOverride", cascade="all, delete-orphan", passive_deletes=True,
        overlaps="permission",
    )
    roles = relationship(
        "Role", secondary="role_permissions", back_populates="permissions"
    )


class RolePermission(Base):
    """Mapping table between roles and permissions."""

    __tablename__ = "role_permissions"
    __table_args__ = (
        UniqueConstraint("role_id", "permission_id", name="uq_role_permission"),
        Index("ix_role_permissions_role", "role_id"),
        Index("ix_role_permissions_perm", "permission_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    role_id = Column(Integer, ForeignKey("roles.id"), nullable=False)
    permission_id = Column(Integer, ForeignKey("permissions.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    role = relationship("Role", back_populates="role_permissions")
    permission = relationship("Permission", back_populates="role_permissions")


class PasswordPolicy(Base):
    """Configurable password policy stored in DB (single-row)."""

    __tablename__ = "password_policy"

    id = Column(Integer, primary_key=True, index=True)
    # Requirements
    min_length = Column(Integer, nullable=False, default=8)
    min_classes = Column(
        Integer, nullable=False, default=3
    )  # number of character classes required (1-4)
    disallow_username_email = Column(Boolean, nullable=False, default=True)
    passphrase_enabled = Column(Boolean, nullable=False, default=True)
    passphrase_min_length = Column(Integer, nullable=False, default=16)
    # Lifecycle
    history_count = Column(Integer, nullable=False, default=5)
    expiration_days = Column(Integer, nullable=True)  # null or 0 to disable
    # Lockout / reset
    max_failed_attempts = Column(Integer, nullable=False, default=5)
    lockout_minutes = Column(Integer, nullable=False, default=3)
    reset_token_ttl_minutes = Column(Integer, nullable=False, default=15)
    # Privileged
    require_mfa_for_privileged = Column(Boolean, nullable=False, default=True)
    # Two-step sign-in: "required" | "admins" | "optional" (services.mfa_policy).
    # Changed only through its own confirmed route, never the policy PUT.
    mfa_policy = Column(String(16), nullable=False, default="required", server_default="required")

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class FirewallDirection(str, enum.Enum):
    inbound = "inbound"
    outbound = "outbound"


class FirewallAction(str, enum.Enum):
    allow = "allow"
    deny = "deny"


class DeviceStatus(str, enum.Enum):
    approved = "approved"
    pending = "pending"
    blocked = "blocked"


class TrustedDevice(Base):
    """A browser known to the OpenNVR app-layer firewall.

    ``approved`` may use OpenNVR; ``pending`` has logged in but awaits an admin
    decision (blocked meanwhile); ``blocked`` is explicitly denied. The first
    browser to authenticate on a fresh install is auto-approved so the installer
    is never locked out.

    Identity is ``device_token_hash`` — the SHA-256 of a long random token the
    server issues at login and stores in an HttpOnly cookie (it outlives the
    session, so logging out never costs an approval). Identity is deliberately
    NOT the client IP: NAT collapses every device behind one address (Docker
    Desktop's port forwarding makes all LAN clients look like the bridge
    gateway), so an IP can neither distinguish nor reliably re-identify a
    device. ``ip_address`` is retained as metadata for the admin UI only.
    Granularity is therefore per browser profile: a second profile, another
    browser, or cleared cookies enroll as a new device needing approval.
    """

    __tablename__ = "trusted_devices"

    id = Column(Integer, primary_key=True, index=True)
    device_token_hash = Column(String(64), nullable=True, unique=True, index=True)
    # Metadata ("last seen from"), NOT identity — see the class docstring.
    ip_address = Column(String(45), nullable=True, index=True)
    label = Column(String(100), nullable=True)
    status = Column(
        SAEnum(DeviceStatus), nullable=False, default=DeviceStatus.pending
    )
    user_agent = Column(String(400), nullable=True)
    first_seen = Column(DateTime(timezone=True), server_default=func.now())
    last_seen = Column(DateTime(timezone=True), server_default=func.now())
    attempt_count = Column(Integer, nullable=False, default=1)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    auto_enrolled = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class FirewallRule(Base):
    """Firewall rule with simple fields and prioritization."""

    __tablename__ = "firewall_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    direction = Column(
        SAEnum(FirewallDirection), nullable=False, default=FirewallDirection.inbound
    )
    protocol = Column(String(8), nullable=False, default="tcp")  # tcp/udp/any
    port_from = Column(Integer, nullable=True)
    port_to = Column(Integer, nullable=True)
    sources = Column(Text, nullable=True)  # comma-separated CIDRs
    action = Column(
        SAEnum(FirewallAction), nullable=False, default=FirewallAction.allow
    )
    enabled = Column(Boolean, nullable=False, default=True)
    priority = Column(Integer, nullable=False, default=100)
    hit_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class SecuritySetting(Base):
    """Generic key->JSON security settings storage (ports/platform_access/nat)."""

    __tablename__ = "security_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(50), unique=True, nullable=False, index=True)
    json_value = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class AppAlert(Base):
    """Operator-facing alert inbox (§11.5 app-emitted alerts).

    Apps publish alerts onto ``opennvr.alerts.>`` (the SDK's
    NatsAlertChannel); until this table nothing consumed them — alerts
    reached stdout and the bus and stopped there, so "alarm on unknown
    vehicle" fired into a log nobody watches. One row per fired alert;
    the UI polls unacknowledged rows, rings per severity, and writes the
    acknowledgement back here so every open browser stops ringing at
    once.

    ``camera_id`` is the wire HANDLE (``cam3``) exactly as the producer
    sent it — alerts must survive producers the core doesn't know
    (adapters, future kai-c policy alerts), so no FK.
    """

    __tablename__ = "app_alerts"
    __table_args__ = (
        Index("ix_app_alerts_unacked", "acknowledged_at", "fired_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # Producer-assigned id — the dedup key for at-least-once delivery.
    alert_id = Column(String(64), unique=True, nullable=False, index=True)
    fired_at = Column(DateTime(timezone=True), nullable=False)
    severity = Column(String(16), nullable=False)   # low|medium|high|critical
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    source_kind = Column(String(30), nullable=True)     # app|adapter|kai-c
    source_name = Column(String(100), nullable=True, index=True)
    camera_id = Column(String(60), nullable=True, index=True)
    correlation_id = Column(String(64), nullable=True)
    evidence = Column(Text, nullable=True)              # JSON, as received
    tags = Column(Text, nullable=True)                  # JSON list
    # What KIND of alert this is, in the producer's own vocabulary
    # ("scanner_flag", "no_scan", "package_taken"). Severity says how
    # loudly to ring; this says what happened, and is what an operator
    # filters a month of history by. Indexed for exactly that.
    alert_type = Column(String(40), nullable=True, index=True)
    # Evidence PHOTOS, as relative paths into the evidence store — never
    # the image bytes. Apps upload each JPEG first (see the app-platform
    # evidence endpoint) and send only paths, because the alert itself
    # travels over NATS, whose default payload ceiling is 1 MB: a couple
    # of base64 crops exceed it and the broker drops the whole alert.
    images = Column(Text, nullable=True)                # JSON {name: rel_path}
    # When the thing the alert is ABOUT was seen, as opposed to fired_at,
    # which is when the app got round to deciding. Producers that know it
    # send it in the alert's evidence; NULL for everyone else, and
    # readers fall back to fired_at.
    #
    # fired_at stays the sort key. An inbox ordered by observed time is
    # not append-only — a read that took longer to OCR would insert its
    # alarm ABOVE ones already on the guard's screen, where it is
    # scrolled past rather than seen. So: order by arrival, display when
    # it happened.
    observed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    acknowledged_by = Column(Integer, ForeignKey("users.id"), nullable=True)


class GuardScreening(Base):
    """One entry screening, as ruled on by the guard-scan app.

    EVERY screening lands here, the clean ones included. That is the
    point of the table: compliance is complete scans over all
    screenings, and a store of only the failures can tell you how many
    alerts there were but never what share of the day went right.

    Written by ``services/guardscan_event_consumer.py`` from contracted
    ``screening.completed.v1`` events. The app measures; core remembers —
    so the app can restart, or be reinstalled, without losing the record.
    Retention: the consumer prunes rows older than RETENTION_DAYS.
    """

    __tablename__ = "guard_screenings"
    __table_args__ = (
        Index("ix_guard_screenings_cam_ts", "camera_id", "ended_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    #: Producer-assigned, and the dedup key: the bus is at-least-once,
    #: so a redelivered screening must not become a second row and a
    #: second entry in the day's denominator.
    session_id = Column(String(40), unique=True, nullable=False, index=True)
    #: Core camera id, parsed from the platform handle ("cam3" → 3), so
    #: reads owner-scope through the cameras table like every other
    #: surface. NULL when the producer used a handle core doesn't know.
    camera_id = Column(Integer, nullable=True, index=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=False, index=True)
    #: compliant | partial | incomplete | no_scan
    verdict = Column(String(20), nullable=False, index=True)
    score = Column(Float, nullable=False, default=0.0)
    coverage = Column(Float, nullable=True)
    order_score = Column(Float, nullable=True)
    #: Which surfaces were covered, and which were not (JSON lists).
    steps_done = Column(Text, nullable=True)
    steps_missing = Column(Text, nullable=True)
    #: Whether the wand's indicator lit during this screening.
    flagged = Column(Boolean, nullable=False, default=False)
    #: How the screening ended — left, complete, timeout, feed_lost.
    ended_by = Column(String(30), nullable=True)
    duration_s = Column(Float, nullable=True)
    engaged_s = Column(Float, nullable=True)
    #: Who was on duty. The app supplies a stable key per guard it can
    #: tell apart; the name is resolved from the roster at write time,
    #: and stays NULL until someone says who that is.
    guard_key = Column(String(64), nullable=True, index=True)
    guard_name = Column(String(100), nullable=True)
    #: Evidence photos (JSON {name: relative path}), so the screening
    #: list can show who was scanned without going via the alert.
    images = Column(Text, nullable=True)
    #: The alert this screening raised, if it raised one.
    alert_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    """Audit log of significant user and system actions.

    Typical actions: login, logout, user.create, user.update, camera.create, camera.update,
    camera.delete, camera.permission.assign, camera.permission.revoke, settings.update,
    camera_config.update, camera.provision, camera.unprovision, stream.start, stream.stop, stream.restart, mfa.enable, mfa.disable
    """

    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    action = Column(String(64), nullable=False, index=True)
    entity_type = Column(String(64), nullable=True, index=True)
    entity_id = Column(String(128), nullable=True, index=True)
    details = Column(Text, nullable=True)  # JSON string or plain text
    ip = Column(String(64), nullable=True)
    user_agent = Column(Text, nullable=True)

    # Actor
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    # Correlation id of the request that caused this row: the client's
    # X-Correlation-Id when it sent a valid one (e.g. Home Assistant's context
    # id), else the request's own id. Joins an external action to our audit trail.
    correlation_id = Column(String(64), nullable=True, index=True)


class AIModel(Base):
    """AI Model configuration for inference tasks."""

    __tablename__ = "ai_models"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    model_name = Column(
        String(50), nullable=False
    )  # yolov8, yolov11, blip, insightface
    task = Column(
        String(50), nullable=False, index=True
    )  # person_detection, person_counting, etc.
    config = Column(Text, nullable=True)  # JSON string for additional options
    enabled = Column(Boolean, default=True)

    # Source configuration - supports both live cameras and recordings
    source_type = Column(
        String(20), nullable=False, default="live", index=True
    )  # "live" or "recording"
    assigned_camera_id = Column(
        Integer, nullable=True, index=True
    )  # For live: camera ID
    recording_path = Column(
        Text, nullable=True
    )  # For recording: relative path to video file

    inference_interval = Column(
        Integer, nullable=True, default=2
    )  # Seconds between inference runs (live only)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    detection_results = relationship(
        "AIDetectionResult", back_populates="model", cascade="all, delete-orphan"
    )


class AIDetectionResult(Base):
    """AI detection/inference results storage."""

    __tablename__ = "ai_detection_results"

    id = Column(Integer, primary_key=True, index=True)
    model_id = Column(Integer, ForeignKey("ai_models.id"), nullable=False, index=True)
    camera_id = Column(Integer, nullable=True, index=True)
    task = Column(String(50), nullable=False, index=True)

    # Detection data
    label = Column(String(100), nullable=True)
    confidence = Column(Float, nullable=True)
    bbox_x = Column(Integer, nullable=True)
    bbox_y = Column(Integer, nullable=True)
    bbox_width = Column(Integer, nullable=True)
    bbox_height = Column(Integer, nullable=True)
    count = Column(Integer, nullable=True)  # For counting tasks
    caption = Column(Text, nullable=True)  # For captioning tasks

    # Metadata
    latency_ms = Column(Integer, nullable=True)
    annotated_image_uri = Column(Text, nullable=True)
    executed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    # Relationships
    model = relationship("AIModel", back_populates="detection_results")


# Cloud Provider Support Models


class CloudProviderCredential(Base):
    """Encrypted cloud provider credentials with tenant isolation."""

    __tablename__ = "cloud_provider_credentials"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String(50), nullable=False, index=True)
    encrypted_token = Column(Text, nullable=False)
    token_hash = Column(String(64), nullable=False, index=True)
    encryption_key_id = Column(String(50), nullable=False)
    name = Column(String(100), nullable=True)
    account_info = Column(
        Text, nullable=True
    )  # JSON string, not JSON type - matches actual DB
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=True, onupdate=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User", back_populates="cloud_credentials")
    models = relationship(
        "CloudProviderModel", back_populates="credential", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_cloud_cred_user_provider", "user_id", "provider"),
        UniqueConstraint("user_id", "token_hash", name="uq_user_token"),
    )


class CloudProviderModel(Base):
    """User-configured cloud AI models with allowlist support."""

    __tablename__ = "cloud_provider_models"

    model_config = {"protected_namespaces": ()}  # Allow model_ prefix

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    credential_id = Column(
        String(36), ForeignKey("cloud_provider_credentials.id"), nullable=False
    )
    provider = Column(String(50), nullable=False)
    model_id = Column(String(200), nullable=False)
    task = Column(String(50), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    config = Column(
        Text, nullable=True
    )  # Actual DB has 'config', not 'default_parameters'
    enabled = Column(Boolean, nullable=False, server_default="true")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user = relationship("User", back_populates="cloud_models")
    credential = relationship("CloudProviderCredential", back_populates="models")
    inference_results = relationship(
        "CloudInferenceResult", back_populates="model", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_cloud_model_user_task", "user_id", "task"),
        UniqueConstraint("user_id", "model_id", name="uq_user_model_id"),
    )


class CloudInferenceResult(Base):
    """Inference results from cloud providers."""

    __tablename__ = "cloud_inference_results"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    model_id = Column(Integer, ForeignKey("cloud_provider_models.id"), nullable=False)
    provider = Column(String(50), nullable=False)
    model_name = Column(String(200), nullable=False)
    task = Column(String(50), nullable=False, index=True)
    status = Column(String(20), nullable=False)
    result_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    latency_ms = Column(Integer, nullable=True)
    provider_request_id = Column(String(100), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User")
    model = relationship("CloudProviderModel", back_populates="inference_results")

    __table_args__ = (Index("ix_cloud_result_user_date", "user_id", "created_at"),)


class AIInferenceJob(Base):
    """Async inference job tracking."""

    __tablename__ = "ai_inference_jobs"

    model_config = {"protected_namespaces": ()}  # Allow model_ prefix

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    model_id = Column(Integer, ForeignKey("cloud_provider_models.id"), nullable=False)
    provider = Column(String(50), nullable=False)
    model_name = Column(String(200), nullable=False)
    task = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False, index=True)
    input_json = Column(Text, nullable=False)
    parameters_json = Column(Text, nullable=True)
    result_id = Column(
        String(36), ForeignKey("cloud_inference_results.id"), nullable=True
    )
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User")
    model = relationship("CloudProviderModel")
    result = relationship("CloudInferenceResult")

    __table_args__ = (Index("ix_job_status_created", "status", "created_at"),)


class TenantQuota(Base):
    """Rate limiting and quota enforcement per user per provider."""

    __tablename__ = "tenant_quotas"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    provider = Column(String(50), nullable=False)
    daily_quota = Column(Integer, nullable=False)
    monthly_quota = Column(Integer, nullable=False)
    concurrent_limit = Column(Integer, nullable=False)
    daily_usage = Column(Integer, nullable=False, default=0)
    monthly_usage = Column(Integer, nullable=False, default=0)
    concurrent_usage = Column(Integer, nullable=False, default=0)
    daily_reset_at = Column(DateTime(timezone=True), nullable=True)
    monthly_reset_at = Column(DateTime(timezone=True), nullable=True)
    circuit_state = Column(String(20), nullable=False, default="closed")
    circuit_failure_count = Column(Integer, nullable=False, default=0)
    circuit_last_failure = Column(DateTime(timezone=True), nullable=True)
    circuit_half_open_successes = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user = relationship("User", back_populates="quotas")

    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_user_provider_quota"),
    )


class CameraGroup(Base):
    """A named set of cameras ("Floor 2", "Entrances", RBAC P6-1). Roles and
    people given the group reach every camera in it at the tiers of their
    CameraGroupAccess row, like a grant on each, including cameras added to
    the group later. The permission for the action still comes from roles.

    The built-in group with ``key == "all"`` ("All cameras") has no member
    rows: it holds every camera there is, and cannot be edited or deleted
    (services.camera_groups)."""

    __tablename__ = "camera_groups"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    #: ``all`` for the built-in All cameras group; NULL for every other.
    key = Column(String(32), nullable=True, unique=True)
    description = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CameraGroupMember(Base):
    """A camera in a group."""

    __tablename__ = "camera_group_members"

    group_id = Column(Integer, ForeignKey("camera_groups.id", ondelete="CASCADE"), primary_key=True)
    camera_id = Column(Integer, ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True,
                       index=True)


class CameraGroupAccess(Base):
    """A role's or a person's tiers on every camera of a group: exactly one
    of ``role_id`` and ``user_id`` is set."""

    __tablename__ = "camera_group_access"
    __table_args__ = (
        UniqueConstraint("group_id", "role_id", name="uq_camera_group_role"),
        UniqueConstraint("group_id", "user_id", name="uq_camera_group_user"),
    )

    id = Column(Integer, primary_key=True, index=True)
    group_id = Column(Integer, ForeignKey("camera_groups.id", ondelete="CASCADE"), nullable=False,
                      index=True)
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    can_view = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    can_manage = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    can_hear = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    # RBAC P6-4: when this ends (UTC); services.access_expiry removes it then.
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)


class RoleCameraAccess(Base):
    """A role's tiers on one camera: what a CameraPermission grant is for a
    person, given to everyone holding the role (as their primary role or an
    extra one). Set by a superuser from the Roles page."""

    __tablename__ = "role_camera_access"
    __table_args__ = (UniqueConstraint("role_id", "camera_id", name="uq_role_camera"),)

    id = Column(Integer, primary_key=True, index=True)
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False,
                       index=True)
    can_view = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    can_manage = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    can_hear = Column(Boolean, nullable=False, default=False, server_default=sa_false())


class FootageRequest(Base):
    """A footage export or deletion waiting for a second person (RBAC P6-5).

    Made by the server when the site's two-person policy is on and someone
    asks for the action. A holder of ``recordings.approve`` who is not the
    requester approves or denies it; an approval lets the requester do
    exactly that action, once, within ``use_by``. services.footage_approval.
    """

    __tablename__ = "footage_requests"

    id = Column(Integer, primary_key=True, index=True)
    # export | delete_segment | delete_orphan
    kind = Column(String(20), nullable=False)
    camera_id = Column(Integer, ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True,
                       index=True)
    # What exactly: {"start", "duration"} | {"segment"} | {"orphan_id"}
    params = Column(JSON, nullable=False)
    requested_by = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
                          index=True)
    # pending | approved | denied | used | expired
    state = Column(String(16), nullable=False, default="pending", index=True)
    decided_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    note = Column(String(300), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    use_by = Column(DateTime(timezone=True), nullable=True)
    used_at = Column(DateTime(timezone=True), nullable=True)


class RevokedSession(Base):
    """A signed-in session that was ended (logout): its access and refresh
    tokens carry this ``sid`` and are refused until they would have expired
    anyway, when the row is pruned (services.sessions)."""

    __tablename__ = "revoked_sessions"

    sid = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Why, when not a plain sign-out: "replaced" by a newer sign-in of the
    # same account under the single sign-in policy.
    reason = Column(String(20), nullable=True)


class UserSession(Base):
    """One sign-in of an account (its ``sid``): where from and when last
    used, so the account's open sessions can be listed, and ended or asked
    about under the single sign-in policy (services.sessions)."""

    __tablename__ = "user_sessions"

    sid = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # The account's token_version at sign-in: a password or MFA reset ends it.
    token_version = Column(Integer, nullable=False, default=0)
    method = Column(String(20), nullable=True)
    ip = Column(String(64), nullable=True)
    user_agent = Column(String(300), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False, index=True)


class ApiToken(Base):
    """A long-lived API credential for a non-browser client (HA-101).

    Created by a user for, typically, the Home Assistant integration. The
    secret (``onvr_<prefix>_<random>``) is shown once and only its SHA-256 is
    stored. A token acts as its owner but can never exceed them: its
    effective permissions are its ``scopes`` intersected with the owner's,
    and its cameras are ``camera_ids`` intersected with the owner's visible
    cameras. It is also limited to the API routes listed in
    ``services.api_tokens.TOKEN_ROUTES``, and it never counts as a superuser.
    """

    __tablename__ = "api_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(64), nullable=False)
    #: Public, non-secret part of the token, for display and lookup.
    prefix = Column(String(16), nullable=False, unique=True, index=True)
    token_hash = Column(String(64), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    #: Permission names this token may use (JSON list).
    scopes = Column(JSON, nullable=False)
    #: Camera ids this token may touch (JSON list); NULL = all the owner can see.
    camera_ids = Column(JSON, nullable=True)
    #: CIDRs the token may be used from (JSON list); NULL = anywhere.
    allowed_cidrs = Column(JSON, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    last_used_ip = Column(String(64), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    #: Set when an administrator reset the owner's password or two-factor
    #: sign-in (RBAC plan D17): the token stops working until its owner,
    #: signed in again, resumes it. ``suspended_reason``: password_reset |
    #: mfa_reset.
    suspended_at = Column(DateTime(timezone=True), nullable=True)
    suspended_reason = Column(String(32), nullable=True)
    #: Set on a short-lived, read-only session token minted BY another token
    #: (``POST /api-tokens/session``, a dashboard card): it never outlives,
    #: and is revoked with, its parent.
    parent_id = Column(Integer, ForeignKey("api_tokens.id", ondelete="CASCADE"),
                       nullable=True, index=True)


class InstalledApp(Base):
    """One registered vertical-detector app (App SDK spec §05).

    Apps self-register on boot via ``POST /api/v1/apps/register`` —
    the same shape adapters use against KAI-C. ``manifest_json`` is the
    ``AppManifest.to_dict()`` snapshot; ``config_json`` is operator
    config validated against ``manifest_json["params"]``.
    """

    __tablename__ = "installed_apps"

    # The manifest id, e.g. "loitering-detection" — apps upsert by it.
    id = Column(String(100), primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    category = Column(String(100), nullable=True)
    version = Column(String(50), nullable=False)
    url = Column(String(500), nullable=False)  # e.g. http://loitering:9200
    manifest_json = Column(JSON, nullable=False)
    config_json = Column(JSON, nullable=False, default=dict)
    enabled = Column(Boolean, default=False, nullable=False)
    # Operator opt-in: may this app's overlay.boxes.v1 events be drawn
    # over the live video? Off by default — an app drawing on the
    # operator's screen is a privilege the operator grants, per app.
    overlay_enabled = Column(Boolean, default=False, nullable=False, server_default="0")
    # registered | ok | unreachable
    status = Column(String(20), nullable=False, default="registered")
    last_seen = Column(DateTime(timezone=True), nullable=True)
    # The app's OWN credential (services/app_keys.py): SHA-256 of the
    # ``oak_…`` key minted at registration and handed back exactly once.
    # NULL = no key issued (a pre-credential registration, or revoked).
    # With it the app reads only its own config/status and its own
    # camera roster; the deployment's INTERNAL_API_KEY stays for
    # platform components (detect-pipeline, KAI-C, the agent).
    api_key_hash = Column(String(64), nullable=True, index=True)
    api_key_issued_at = Column(DateTime(timezone=True), nullable=True)
    # The SDK version the app last registered with — decides whether core
    # may still forward the site key on the action / entitlement calls
    # (SDK < 0.6 gates them on it) or signs them per app instead.
    sdk_version = Column(String(32), nullable=True)
    # bcrypt of the app key, for the apps bus (nats-apps): the app joins
    # NATS as user=<app id>, password=<its key>; core renders this into
    # the bus's users file (services/nats_users.py). Cleared on revoke.
    nats_password_bcrypt = Column(String(80), nullable=True)
    # Hosts the operator allowed this install to reach through the egress
    # proxy, on top of what its catalog listing declared
    # (services/app_egress.py). A JSON list of host rules.
    egress_allow = Column(JSON, nullable=True)
    # What this app was approved to do on the apps bus beyond the base set
    # (services/nats_users.py): {"scopes": [...], "families": [...]}. Set at
    # first registration from the manifest; a later manifest that asks for
    # more waits for a superuser's approval. NULL = from before approvals
    # (the manifest's own asks stand).
    approved_scopes = Column(JSON, nullable=True)
    # Licensed apps (manifest ``entitlement: license_key``): the key the
    # administrator entered, Fernet-encrypted at rest and never returned;
    # and the app's own verdict on it (services/app_entitlements.py).
    # status: none | unverified | valid | invalid.
    license_key_encrypted = Column(Text, nullable=True)
    entitlement_status = Column(String(16), nullable=False, default="none",
                                server_default="none")
    entitlement_plan = Column(String(100), nullable=True)
    entitlement_expires_at = Column(DateTime(timezone=True), nullable=True)
    entitlement_message = Column(String(500), nullable=True)
    entitlement_limits = Column(JSON, nullable=True)
    entitlement_checked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class AppState(Base):
    """Durable per-app key/value state (the SDK's ``client.state``).

    Apps kept everything in memory (``KeyedState``) or invented a SQLite
    file each; a restart forgot the register, the cooldowns, the last
    seen plate. One small table, namespaced by app id, readable and
    writable only with that app's key (or the site key naming the app):
    a JSON value per key, last-write-wins.
    """

    __tablename__ = "app_state"

    app_id = Column(String(100), ForeignKey("installed_apps.id", ondelete="CASCADE"),
                    primary_key=True)
    key = Column(String(200), primary_key=True)
    value = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(),
                        onupdate=func.now())


class AppInstallIntent(Base):
    """Desired-state record for the opt-in one-click app installer.

    This is the seam that keeps the web app out of Docker. The
    ``POST /apps/index/{id}/install`` and ``/uninstall`` endpoints do
    exactly three things — validate the id against the curated index,
    upsert one row here, and audit — and nothing else. They never spawn
    a subprocess, hold the docker socket, or run compose.

    A separate, minimally-privileged reconciler
    (``scripts/app-installer``) is the ONLY component that touches
    Docker: it polls this table, and for each row drives ``docker
    compose`` up (``desired="installed"``) or down (``desired="absent"``),
    then writes back ``status``/``message``. The primary key is the
    curated app id (one intent per app, upsert on re-request), mirroring
    ``installed_apps``.

    Security notes:
    * ``image`` / ``image_digest`` are copied from the curated index at
      write time, never from user input — an id not in the index is
      rejected before a row is ever created.
    * ``image_digest`` is the sha256 the reconciler pins to. When NULL
      the image is unpinned (dev only); the reconciler logs a loud
      warning and the operator is told not to run it in production.
    """

    __tablename__ = "app_install_intents"

    # The curated app id, e.g. "loitering-detection" (must exist in
    # apps_index.yml). Upsert on re-request, same as installed_apps.
    id = Column(String(100), primary_key=True, index=True)
    # Canonical image ref + optional sha256 digest, both copied from the
    # curated index entry at write time (never from the request body).
    image = Column(String(500), nullable=False)
    image_digest = Column(String(100), nullable=True)  # sha256:... or NULL
    # What the operator wants: installed | absent.
    desired = Column(String(20), nullable=False, default="installed")
    # Where the reconciler is: pending | applied | failed.
    status = Column(String(20), nullable=False, default="pending")
    # Human-readable last-reconcile note (compose stderr on failure, etc).
    message = Column(Text, nullable=True)
    # Actor bookkeeping — who requested the current desired state.
    requested_by = Column(String(100), nullable=True)
    requested_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class VehiclePose(Base):
    """Where a vehicle carrying a camera was: one ``vehicle.pose.v1`` from
    the bus (a drone or ROV over MAVLink, a robot over ROS 2). Written by
    ``services/vehicle_pose_consumer.py``; read as the camera's track, and
    to say where each of its detections was seen. Retention: the consumer
    prunes rows older than 30 days."""

    __tablename__ = "vehicle_poses"
    __table_args__ = (Index("ix_vehicle_poses_cam_ts", "camera_id", "ts"),)

    id = Column(Integer, primary_key=True, index=True)
    # The vehicle's camera, parsed from the handle ("cam7" -> 7): a track
    # is scoped like everything else the camera recorded.
    camera_id = Column(Integer, nullable=False)
    vehicle = Column(String(64), nullable=False)
    kind = Column(String(16), nullable=False)
    ts = Column(DateTime(timezone=True), nullable=False)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    alt_m = Column(Float, nullable=True)
    rel_alt_m = Column(Float, nullable=True)
    depth_m = Column(Float, nullable=True)
    heading_deg = Column(Float, nullable=True)
    ground_speed_mps = Column(Float, nullable=True)
    fix = Column(String(8), nullable=False, default="none")
    armed = Column(Boolean, nullable=False, default=False)
    mode = Column(String(32), nullable=True)
    battery_pct = Column(Integer, nullable=True)


class OccupancySample(Base):
    """One sampled zone head-count from the bus (RFC round: occupancy
    history). Written by ``services/occupancy_event_consumer.py`` from
    contracted ``occupancy.changed.v1`` events — change-driven samples,
    not per-frame — and read by the Occupancy page's history charts.
    Retention: the consumer prunes rows older than 90 days."""

    __tablename__ = "occupancy_samples"

    id = Column(Integer, primary_key=True, index=True)
    # Core camera id, parsed from the platform handle ("cam3" → 3) so
    # history queries owner-scope through the cameras table like every
    # other read surface.
    camera_id = Column(Integer, nullable=False, index=True)
    count = Column(Integer, nullable=False)
    # The committed alerting band at sample time: normal | over | under
    # (additive — future producers may add bands).
    level = Column(String(16), nullable=False, default="normal")
    ts = Column(DateTime(timezone=True), nullable=False, index=True)


class OccupancyHeatmap(Base):
    """One camera-hour of the spatial heatmap (``occupancy.heatmap.v1``).

    The occupancy app bins every watched detection's FOOT point into a
    fixed unit-space grid and ships sparse deltas every minute or so;
    the consumer sums them into the row for that camera and hour. The
    Occupancy page sums rows over any window (last hour, today, 7 days)
    and paints the grid over a still of the camera. ``cells`` is a flat
    ``cols * rows`` list of ints, row-major, top-left first — small
    enough (48x27 = 1296 ints) that JSON beats a bytes column for
    dialect portability. Retention: pruned with the samples (90 days).
    """

    __tablename__ = "occupancy_heatmaps"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(Integer, nullable=False, index=True)
    # The hour bucket the deltas fell in (UTC, minute/second zeroed).
    hour_start = Column(DateTime(timezone=True), nullable=False, index=True)
    cols = Column(Integer, nullable=False)
    rows = Column(Integer, nullable=False)
    cells = Column(JSON, nullable=False)
    # Frames that contributed — lets the page normalise "hits per frame"
    # so a busy hour and a quiet hour paint on the same scale.
    frames = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class OccupancyFootfall(Base):
    """One camera-hour of footfall and dwell (``occupancy.footfall.v1``).

    Entries/exits are crossings of the camera's entry line (a→b in,
    b→a out); dwell is per finished stay inside the zone. Deltas are
    summed into the row for that camera and hour, like the heatmap;
    the page reads any window as sums and averages. Pruned with the
    samples (90 days)."""

    __tablename__ = "occupancy_footfall"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(Integer, nullable=False, index=True)
    hour_start = Column(DateTime(timezone=True), nullable=False, index=True)
    entries = Column(Integer, nullable=False, default=0)
    exits = Column(Integer, nullable=False, default=0)
    dwell_count = Column(Integer, nullable=False, default=0)
    dwell_seconds = Column(Float, nullable=False, default=0.0)
    dwell_max_seconds = Column(Float, nullable=False, default=0.0)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class CameraZone(Base):
    """A named area of one camera's picture (HA-109).

    ``polygon`` is ``[[x, y], ...]`` normalised to 0..1 of the frame, the
    same space as the overlay boxes. A visit is "in" a zone when a point of
    its path (the bottom-centre of the box: where the object stands) falls
    inside. ``labels`` optionally limits the zone to some object labels.
    """

    __tablename__ = "camera_zones"
    __table_args__ = (
        UniqueConstraint("camera_id", "name", name="uq_camera_zone_name"),
    )

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(60), nullable=False)
    polygon = Column(JSON, nullable=False)
    labels = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class CameraMask(Base):
    """A part of one camera's picture Tier-0 must ignore.

    ``kind`` is ``motion`` (pixels under it never count as motion, so a
    burned-in clock or a tree in the wind never wakes the detector) or
    ``object`` (a detection standing inside it — the bottom-centre of its
    box — is dropped before it can start a track; ``labels`` optionally
    limits that to some object labels). ``polygon`` is ``[[x, y], ...]``
    normalised to 0..1 of the frame, the same space as CameraZone. The
    detect-pipeline reads them from the camera-agent sources listing.
    """

    __tablename__ = "camera_masks"
    __table_args__ = (
        UniqueConstraint("camera_id", "name", name="uq_camera_mask_name"),
    )

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(60), nullable=False)
    kind = Column(String(16), nullable=False, default="motion")
    polygon = Column(JSON, nullable=False)
    labels = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class CameraTour(Base):
    """A Live View tour: camera sets a display board cycles through.

    ``pages`` is ``[{label, layout_id, duration_s, camera_ids}, ...]``, one
    entry per screenful. The column is still named ``steps``: tours began
    as steps that paged through more cameras than their layout held, and
    such a row is split into pages when it is read (routers/tours.py).
    Camera ids are kept as plain JSON, not a join table: a camera can be
    hard-deleted, and a tour must survive that by simply dropping it on
    read (routers/tours.py filters every page to the viewer's cameras).
    Global like the window layouts it references; seeing one needs
    ``live.view``, changing one needs ``cameras.manage``.
    """

    __tablename__ = "camera_tours"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    pages = Column("steps", JSON, nullable=False)
    # How the wall draws and reacts: {"fit": "fit"|"fill", "alerts": {...}};
    # see routers/tours.py TourSettings. NULL = the defaults.
    settings = Column(JSON, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    # Bumped on every save; an edit names the revision it started from so
    # two admins cannot silently overwrite each other (409 instead).
    revision = Column(Integer, nullable=False, default=1, server_default="1")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WorkflowRun(Base):
    """One run of a workflow (RFC #620, §8): created when a trigger
    matches, then each step is written before the next starts.

    ``workflow_id`` and ``workflow_version`` point at the ``workflows`` and
    ``workflow_versions`` tables once the engine adds them; plain columns
    until then. ``correlation_id`` goes on every alert, notification and
    action the run causes. ``test`` runs perform no action."""

    __tablename__ = "workflow_runs"

    id = Column(Integer, primary_key=True, index=True)
    workflow_id = Column(Integer, nullable=True, index=True)
    workflow_version = Column(Integer, nullable=True)
    correlation_id = Column(String(32), nullable=False, unique=True,
                            default=lambda: uuid.uuid4().hex)
    chain_depth = Column(Integer, nullable=False, default=0)
    test = Column(Boolean, nullable=False, default=True)
    # The event that fired it, as received.
    trigger = Column(JSON, nullable=True)
    # running | waiting (a step waits for a person) | done | failed
    status = Column(String(16), nullable=False, default="running", index=True)
    started_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)

    steps = relationship("WorkflowRunStep", back_populates="run",
                         cascade="all, delete-orphan", order_by="WorkflowRunStep.seq")


class WorkflowRunStep(Base):
    """One step of a run, written before the next step starts.

    ``step_path`` is the step's place in the file (``then[0]``). The AI step's
    columns are ``opennvr_app_sdk.workflows.StepResult.row()`` as it is:
    ``outcome`` is null while the step waits for a person, and ``state``
    holds what resuming needs, only while it waits."""

    __tablename__ = "workflow_run_steps"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("workflow_runs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    step_path = Column(String(120), nullable=False)
    kind = Column(String(16), nullable=False)          # ai | if | action | ...
    # running | waiting | done
    status = Column(String(16), nullable=False, default="running")
    inputs = Column(JSON, nullable=True)
    # The AI step's result.
    mode = Column(String(16), nullable=True)           # look | investigate
    outcome = Column(String(64), nullable=True)
    fields = Column(JSON, nullable=True)
    reason = Column(Text, nullable=True)
    confidence = Column(Float, nullable=True)
    confidence_source = Column(String(32), nullable=True)
    self_reported = Column(Float, nullable=True)
    unsure_reason = Column(String(32), nullable=True)
    proposed = Column(String(64), nullable=True)
    rule = Column(Integer, nullable=True)              # which rule decided, from 1
    evidence = Column(JSON, nullable=True)             # workflow_tool_calls ids
    model = Column(String(120), nullable=True)
    usage = Column(JSON, nullable=True)
    state = Column(JSON, nullable=True)
    started_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)

    run = relationship("WorkflowRun", back_populates="steps")
    tool_calls = relationship("WorkflowToolCall", back_populates="step",
                              cascade="all, delete-orphan", order_by="WorkflowToolCall.seq")

    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_workflow_run_step_seq"),)


class WorkflowToolCall(Base):
    """One model call or tool call of an AI step: the SDK's
    ``TraceRow.as_row()`` as it is, so a run explains itself. ``args_asked``
    is what the model asked for, before any handler normalised it."""

    __tablename__ = "workflow_tool_calls"

    id = Column(String(32), primary_key=True)          # the TraceRow id
    run_step_id = Column(Integer, ForeignKey("workflow_run_steps.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    kind = Column(String(8), nullable=False)           # llm | tool
    name = Column(String(120), nullable=False)
    status = Column(String(16), nullable=False)        # ok | failed | refused | suspended
    mode = Column(String(16), nullable=True)
    args_asked = Column(JSON, nullable=True)
    result = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False)
    ms = Column(Integer, nullable=False, default=0)
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)

    step = relationship("WorkflowRunStep", back_populates="tool_calls")


class Workflow(Base):
    """A workflow (RFC #620): its name, its state and its current version.

    The file itself is in :class:`WorkflowVersion`; every save is a new
    version, so each run records which version decided it. ``state`` is
    the product's, not the file's: ``off``, ``test`` (everything runs,
    actions are recorded as "would have"), or ``on``. New workflows start
    in Test. ``needs_attention`` says why a workflow stopped (a step lost
    its provider), or is null."""

    __tablename__ = "workflows"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    state = Column(String(8), nullable=False, default="test")
    needs_attention = Column(String(300), nullable=True)
    current_version = Column(Integer, nullable=False, default=1)
    #: Whether the current version has an action that moves things; such a
    #: workflow is turned On by an admin only.
    moves_things = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    versions = relationship("WorkflowVersion", back_populates="workflow",
                            cascade="all, delete-orphan", order_by="WorkflowVersion.version")


class WorkflowVersion(Base):
    """One saved version of a workflow file, as written (``workflow: v1``),
    with what it needs (skills, apps, camera roles) as the validator found."""

    __tablename__ = "workflow_versions"
    __table_args__ = (UniqueConstraint("workflow_id", "version", name="uq_workflow_version"),)

    id = Column(Integer, primary_key=True, index=True)
    workflow_id = Column(Integer, ForeignKey("workflows.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    version = Column(Integer, nullable=False)
    yaml = Column(Text, nullable=False)
    needs = Column(JSON, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    workflow = relationship("Workflow", back_populates="versions")


class WorkflowApproval(Base):
    """An Ask a person step waiting for, or given, an answer (RFC #620).

    Its own record, with its own permission (``workflows.approve``), so
    acknowledging alerts never clears one. ``resume`` is where the run
    carries on once answered: the enclosing paths and the run's values,
    so a reply after a restart resumes the run where it stopped. A
    timeout takes the step's ``no_answer`` path, never a reply's: nobody
    chose it."""

    __tablename__ = "workflow_approvals"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("workflow_runs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    step_id = Column(Integer, ForeignKey("workflow_run_steps.id", ondelete="CASCADE"),
                     nullable=True)
    step_path = Column(String(120), nullable=False)
    question = Column(Text, nullable=False)
    who = Column(String(120), nullable=False)
    replies = Column(JSON, nullable=False)
    default_reply = Column(String(120), nullable=True)
    # open | answered | timed_out
    state = Column(String(16), nullable=False, default="open", index=True)
    reply = Column(String(120), nullable=True)
    answered_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)
    timeout_at = Column(DateTime(timezone=True), nullable=False, index=True)
    answered_at = Column(DateTime(timezone=True), nullable=True)
    resume = Column(JSON, nullable=True)
