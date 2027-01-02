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
Main FastAPI application entry point.
Configures the application, middleware, and includes all routers.
"""

import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from core.config import settings

# Auth dependency used to protect routers that ship without their own auth guards
# (ONVIF camera control and Suricata intrusion logs/stream were previously open).
from dependencies import get_current_active_user

# Intrusion-detection logs need network.view (RBAC P3).
from core.permissions import RequirePermission

# Auto-provision imports
from core.database import SessionLocal, init_db, mark_schema_ready, schema_ready, wait_for_database

# Import logging configuration
from core.logging_config import main_logger, setup_logging

# Import request logging middleware
from middleware import RequestLoggingMiddleware
from models import (
    Camera as _Camera,
    CameraConfig as _CameraConfig,
    Permission as _Permission,
)

# Added streams and camera-config routers
from routers import (
    ai_detection_results,
    ai_model_management,
    adapters_catalog,
    ai_models,
    alerts_inbox,
    api_tokens as api_tokens_router,
    zones as zones_router,
    masks as masks_router,
    detection_settings as detection_settings_router,
    evidence_escalation as evidence_escalation_router,
    live_state as live_state_router,
    media as media_router,
    site_mode as site_mode_router,
    entities as entities_router,
    search as search_router,
    apps,
    audit_logs,
    auth,
    mfa as mfa_router,
    camera_config,
    camera_settings,
    cameras,
    app_platform,
    pro_gateway,
    provider_api,
    internal_camera_agent,
    search,
    timeline_events,
    cloud as cloud_router,
    cloud_inference,
    cloud_providers,
    cloud_streaming,
    compliance,
    access_report,
    camera_groups,
    footage_requests,
    events as events_router,
    firmware as firmware_router,
    integrations,
    media_source,
    mediamtx_admin,
    mediamtx_hooks,
    network as network_router,
    occupancy as occupancy_router,
    vehicles as vehicles_router,
    onvif as onvif_router,
    orphaned_recordings,
    password_policy,
    sso,
    auth_settings,
    permissions,
    recordings,
    roles,
    security,
    skills as skills_router,
    streams,
    suricata_logs,
    suricata_stream,
    system,
    system_update,
    tours,
    users,
    delegation as delegation_router,
    webrtc,
    window_settings,
    device_firewall,
    workflows as workflows_router,
    approvals as approvals_router,
    host_agent as host_agent_router,
    webcams as webcams_router,
)
from scripts.init_db import create_initial_data
from services.mediamtx_admin_service import MediaMtxAdminService as _MtxAdmin

# The OpenNVR release this build is cut from. Surfaced in /health and in the
# OpenAPI schema, and quoted in bug reports (see SECURITY.md) — so it tracks the
# git tag, not the API shape. Bump it in the release commit.
__version__ = "0.1.14"

# FFmpeg-based RTSP proxy and recorder removed


# Application lifespan context manager
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Initialize logging first
    setup_logging()
    main_logger.info("Logging system initialized")

    # Camera requests for a provider's cameras go to the provider core's own
    # feature table names (services/pro_features.py, services/camera_http.py).
    from services import pro_features
    pro_features.install()

    # Record the offline-first posture in the audit log before DB init, so it's
    # captured even if the database is unreachable later. See V-009 / V-022.
    try:
        from core.policy import audit_boot_posture, current_posture

        posture = current_posture()
        main_logger.info(
            f"Boot policy: deployment_mode={posture['deployment_mode']} "
            f"ai_sovereignty={posture['ai_sovereignty']} "
            f"detection_overlay={'on' if settings.detection_overlay_enabled else 'OFF'}"
        )
        audit_boot_posture()
        # Warn loudly if the retired ALLOW_REMOTE_MEDIAMTX env var is still set
        # (Pydantic would otherwise ignore it silently). See V-015.
        if os.environ.get("ALLOW_REMOTE_MEDIAMTX"):
            main_logger.warning(
                "ALLOW_REMOTE_MEDIAMTX is set but has been retired; there is no "
                "longer an opt-out. If MediaMTX runs behind a TLS reverse proxy, "
                "move the public URL to MEDIAMTX_EXTERNAL_* (see "
                "docs/SECURITY_ARCHITECTURE.md §2.2) and remove this env var."
            )
    except Exception as exc:
        main_logger.error(f"Failed to record boot posture: {exc}", exc_info=True)

    # Startup
    main_logger.info("Starting up FastAPI application...")
    # Which zone recording names are read in, and a loud line when TZ is not
    # one MediaMTX can load: that shows otherwise only as empty playback.
    try:
        from services.recording_paths import recording_tz_report

        tz_line, tz_problems = recording_tz_report()
        main_logger.info(tz_line)
        for tz_problem in tz_problems:
            main_logger.error(tz_problem)
    except Exception as exc:  # noqa: BLE001 - a log line never stops a start
        main_logger.warning(f"Could not report the recording timezone: {exc}")
    # Every step below needs the database. One that is not reachable yet
    # (still starting, or this container not yet on its network) must not
    # leave core serving with no schema and no admin (#1090): wait, and if
    # it never comes, exit so supervisord starts core again.
    if not wait_for_database(settings.db_startup_wait_seconds):
        raise RuntimeError(
            f"database unreachable for {settings.db_startup_wait_seconds} s; "
            "exiting so core starts again (supervisord)"
        )
    try:
        # Initialize database tables
        init_db()
        mark_schema_ready()
        main_logger.info("Database initialized successfully")
    except Exception as e:
        main_logger.error(f"Database initialization failed: {e}", exc_info=True)

    # Camera uuid backstop: create_all-bootstrapped databases skip the
    # Alembic backfill, and every identity check (markers, quarantine,
    # webhook gate) keys off cameras.uuid — fill any missing before the
    # reconciler/provisioning tasks start.
    try:
        db = SessionLocal()
        try:
            from services.camera_identity import ensure_camera_uuids

            ensure_camera_uuids(db)
        finally:
            db.close()
    except Exception as e:
        main_logger.error(f"Camera uuid backfill failed: {e}", exc_info=True)

    # The built-in All cameras group: a create_all-bootstrapped database
    # skips the migration that makes it.
    try:
        db = SessionLocal()
        try:
            from services.camera_groups import ensure_all_group

            ensure_all_group(db)
        finally:
            db.close()
    except Exception as e:
        main_logger.error(f"All cameras group check failed: {e}", exc_info=True)

    # One superuser: a create_all-bootstrapped database skips the migration
    # that adds the index refusing a second one.
    try:
        from core.database import engine as _engine
        from services.one_superuser import ensure_index

        ensure_index(_engine)
    except Exception as e:
        main_logger.error(f"One-superuser index check failed: {e}", exc_info=True)

    # Integration secrets written before they were encrypted at rest are
    # sealed on the next write; do that write now, once, so no plain
    # password outlives the upgrade.
    try:
        db = SessionLocal()
        try:
            import json as _json

            from sqlalchemy import text as _text
            from sqlalchemy.orm.attributes import flag_modified

            from core.sealed_json import needs_sealing
            from models import Integration as _Integration
            plain_ids = []
            for iid, raw in db.execute(_text("SELECT id, config FROM integrations")).all():
                cfg = _json.loads(raw) if isinstance(raw, str) else raw
                if needs_sealing(cfg):
                    plain_ids.append(iid)
            for row in db.query(_Integration).filter(_Integration.id.in_(plain_ids)).all():
                flag_modified(row, "config")
            if plain_ids:
                db.commit()
                main_logger.info(f"Sealed secrets in {len(plain_ids)} integration config(s)")
        finally:
            db.close()
    except Exception as e:
        main_logger.error(f"Integration secret sealing failed: {e}", exc_info=True)

    # Skills follow apps: retire the camera page's rows, give all-cameras
    # apps their picks, re-project every camera (derived skills from
    # manifests registered before this code exist only after this).
    try:
        db = SessionLocal()
        try:
            from services.skill_assignments import reconcile_on_startup
            stats = reconcile_on_startup(db)
            db.commit()
            main_logger.info(f"Skill assignments reconciled: {stats}")
        finally:
            db.close()
    except Exception as e:
        main_logger.error(f"Skill assignment reconcile failed: {e}", exc_info=True)

    # Seed defaults (roles, permissions, admin user) and ensure admin user exists
    try:
        db = SessionLocal()
        try:
            if db.query(_Permission).count() == 0:
                main_logger.info("Seeding default roles and permissions...")
                create_initial_data()
                main_logger.info("Default data seeding completed")
            else:
                # Always ensure admin user exists on startup
                from core.auth import get_password_hash
                from models import Role as _Role, User as _User

                admin_user = (
                    db.query(_User)
                    .filter(_User.username == settings.default_admin_username)
                    .first()
                )
                # Only re-seed when nobody can administer the system. Until
                # #632 compose never passed DEFAULT_ADMIN_USERNAME, so an
                # install may hold a configured name that never matched its
                # real admin; creating it now would add a second, unclaimed
                # superuser and send the UI back to first-time setup.
                # Any superuser, active or not: a site has one and the
                # database refuses a second (single-superuser plan, S1).
                has_superuser = (
                    db.query(_User.id)
                    .filter(_User.is_superuser.is_(True))
                    .first()
                    is not None
                )
                if not admin_user and has_superuser:
                    main_logger.info(
                        f"Configured admin {settings.default_admin_username!r} "
                        "not found, but a superuser exists; not creating it."
                    )
                elif not admin_user:
                    main_logger.info(
                        "Admin user not found, creating default admin user..."
                    )
                    admin_role = db.query(_Role).filter(_Role.name == "admin").first()
                    if admin_role:
                        # Re-seed: create admin with an unguessable placeholder
                        # hash and force the token-gated first-time-setup flow.
                        import secrets as _secrets
                        admin_user = _User(
                            username=settings.default_admin_username,
                            email=settings.default_admin_email,
                            hashed_password=get_password_hash(
                                _secrets.token_urlsafe(64)
                            ),
                            first_name=settings.default_admin_first_name,
                            last_name=settings.default_admin_last_name,
                            is_active=True,
                            is_superuser=True,
                            password_set=False,  # Requires first-time setup
                            mfa_enabled=True,  # MFA enabled by default
                            role_id=admin_role.id,
                        )
                        db.add(admin_user)
                        db.commit()
                        main_logger.info(
                            f"Default admin user created ({settings.default_admin_username}) - First-time setup required"
                        )
                    else:
                        main_logger.warning(
                            "Admin role not found, running full seed..."
                        )
                        create_initial_data()

            # Permissions on upgrade, in order: enforcement grants first
            # (#1155: the Viewer role gets alerts.view), then permissions
            # added in later releases with their behaviour-preserving
            # backfills, which read those grants (alerts.sound follows
            # alerts.view). See services/permission_upgrade.py.
            from services.permission_upgrade import run as upgrade_permissions

            upgrade_permissions(db)

            # Apps bus: (re)render the per-app NATS users file so the
            # nats-apps leaf server knows every app that holds a key —
            # a fresh volume, a restored DB or a crash mid-write all
            # converge here. No-op when NATS_USERS_CONF is unset.
            try:
                from services.nats_users import write_users_conf

                write_users_conf(db)
            except Exception:
                main_logger.warning("apps-bus users file not written", exc_info=True)

            # If any user still needs first-time setup, arm a one-time token and
            # print it to stdout; it gates /auth/first-time-setup so nobody can
            # race the operator to claim the admin account. Re-armed each boot.
            try:
                from services.first_time_setup_service import maybe_arm

                token = maybe_arm(db)
                if token is not None:
                    banner = (
                        "\n"
                        "================================================================\n"
                        " OpenNVR first-time setup token (one-time use)\n"
                        "----------------------------------------------------------------\n"
                        f"  {token}\n"
                        "----------------------------------------------------------------\n"
                        " Pass this token in the `setup_token` field of\n"
                        " POST /auth/first-time-setup. It is consumed on first\n"
                        " successful use. Restart the server to mint a new one.\n"
                        "================================================================\n"
                    )
                    # Print first so it lands in container/journald stdout even
                    # if the structured logger is misconfigured; then log the
                    # ARMED event (without the token value) for audit.
                    print(banner, flush=True)
                    main_logger.info(
                        "First-time-setup token armed; see stdout for the value."
                    )
            except Exception as exc:
                # The server must still boot even if token arming fails;
                # without a token, /auth/first-time-setup will refuse all
                # attempts, which is the fail-closed posture we want.
                main_logger.error(
                    f"Failed to arm first-time-setup token: {exc}",
                    exc_info=True,
                )
        finally:
            db.close()
    except Exception as e:
        main_logger.error(f"Seeding failed or skipped: {e}", exc_info=True)

    # Auto-provision MediaMTX paths from stored configs (if admin API configured)
    # This runs in background to avoid blocking application startup
    async def background_mediamtx_provisioning():
        """Background task for MediaMTX provisioning that doesn't block startup."""
        try:
            if settings.mediamtx_admin_api and settings.mediamtx_auto_provision:
                main_logger.info(
                    "[MTX] Admin API detected; starting background provisioning..."
                )

                # Add a small delay to allow MediaMTX to start if it's starting up
                import asyncio

                await asyncio.sleep(2)

                from services.mediamtx_startup_service import (
                    MediaMtxStartupService as _MtxStartup,
                )

                # MediaMTX outlives a core restart or update, so a path
                # whose delete failed is still pulling and recording here.
                # Remove those before provisioning, so a deleted server
                # webcam lets go of its device before a replacement starts
                # (#926). Never raises; a failure is logged and skipped.
                await _MtxStartup.sweep_orphan_paths()

                db = SessionLocal()
                try:
                    # Paused (is_active=False) and binned (deleted_at set)
                    # cameras must stay unprovisioned across restarts —
                    # deactivate/delete tear their MediaMTX path down and this
                    # loop must not resurrect it.
                    rows = (
                        db.query(_CameraConfig, _Camera)
                        .join(_Camera, _Camera.id == _CameraConfig.camera_id)
                        .filter(_Camera.is_active == True)
                        .filter(_Camera.deleted_at.is_(None))
                        .all()
                    )
                    provisioned_count = 0
                    failed_count = 0

                    for cfg, cam in rows:
                        try:
                            # Inside the try: a webcam's config mints a publish
                            # token, and one camera's failure must not stop the
                            # rest from being provisioned.
                            payload = _MtxStartup.boot_path_config(cam, cfg)
                            # upsert, not add: when MediaMTX outlives a server
                            # restart every path already exists, and a plain add
                            # leaves each one on whatever config it had.
                            res = await _MtxAdmin.upsert_path(
                                cam.id, cam.ip_address, payload
                            )
                            # The service returns "ok", never "success" — this
                            # counter used to log 0 successes on every startup.
                            if res.get("status") == "ok":
                                provisioned_count += 1
                            else:
                                failed_count += 1

                            main_logger.log_action(
                                "mediamtx.path_provision",
                                camera_id=cam.id,
                                message=f"MediaMTX path provisioned: path={res.get('path')} status={res.get('status')} http={res.get('http_status')}",
                                extra_data={"provision_result": res},
                            )
                        except Exception as e:
                            failed_count += 1
                            main_logger.warning(
                                f"[MTX] provision error camera_id={cam.id}: {e}",
                                extra={"camera_id": cam.id},
                            )
                            # Don't log full traceback for connection errors to reduce noise
                            if "ConnectionError" not in str(type(e)):
                                main_logger.error(
                                    f"[MTX] Unexpected error camera_id={cam.id}: {e}",
                                    extra={"camera_id": cam.id},
                                    exc_info=True,
                                )

                    main_logger.info(
                        f"[MTX] Background provisioning completed: {provisioned_count} success, {failed_count} failed"
                    )
                    # Cameras with no substream stored: find one (ONVIF, then
                    # the vendor rule, each probed) and provision its -sub
                    # path, so Tier-0 detects on the cheap stream without
                    # anyone revisiting cameras added before this existed or
                    # while they were offline. Background, a few at a time.
                    from core.background_tasks import spawn_background as _spawn
                    from services.substream_sweep import run_startup_sweep

                    _spawn(run_startup_sweep(), name="substream-discovery")

                finally:
                    db.close()
            else:
                if not settings.mediamtx_admin_api:
                    main_logger.info(
                        "[MTX] Admin API not configured; skipping auto-provisioning"
                    )
                elif not settings.mediamtx_auto_provision:
                    main_logger.info("[MTX] Auto-provisioning disabled; skipping")
        except Exception as e:
            main_logger.error(
                f"[MTX] Background provisioning failed: {e}", exc_info=True
            )
        finally:
            # Advertise the WebRTC ICE hosts from here, not only from the
            # MediaMTX startup hook: compose starts core after MediaMTX is
            # healthy, so on a cold start that hook fires before this
            # container exists and nothing pushes the public address (STUN
            # or Settings -> WebRTC). Retries in the background until
            # MediaMTX takes the list.
            if settings.mediamtx_admin_api:
                try:
                    from core.background_tasks import spawn_background as _spawn_ice
                    from services.webrtc_ice_host_service import WebRTCIceHostService

                    _spawn_ice(WebRTCIceHostService.apply_on_startup(),
                               name="webrtc-ice-hosts")
                except Exception as e:  # noqa: BLE001
                    main_logger.error(f"[MTX] WebRTC ICE host apply failed to start: {e}",
                                      exc_info=True)
            # Whatever provisioning did (ran, was disabled, or failed):
            # reschedule automatic recording resumes (HA-108) and resume the
            # overdue ones, so a restart never turns "pause for an hour"
            # into "pause forever".
            try:
                from services.recording_pause import restore_on_startup

                await restore_on_startup()
            except Exception as e:  # noqa: BLE001
                main_logger.error(f"[MTX] recording-pause restore failed: {e}",
                                  exc_info=True)
            # Cameras whose detection source is their own analytics: the
            # event subscriptions are asyncio tasks and need re-arming.
            try:
                from services import native_analytics

                await native_analytics.restore_on_startup()
            except Exception as e:
                main_logger.error(f"native analytics restore failed: {e}", exc_info=True)

    # Start background provisioning task
    import asyncio

    # Fire-and-forget tasks MUST go through spawn_background: a bare
    # asyncio.create_task() whose return value is dropped is only weakly
    # referenced by the loop, and the GC really does destroy such tasks
    # mid-flight (field incident: the alerts-inbox consumer was killed
    # one second after subscribing — "coroutine ignored GeneratorExit" —
    # and the site lost its alarm chain until the next restart).
    from core.background_tasks import (
        mark_success,
        register_periodic,
        run_consumer_forever,
        spawn_background,
    )

    spawn_background(background_mediamtx_provisioning(),
                     name="mediamtx-provisioning")

    # Start retention cleanup scheduler
    async def background_retention_cleanup():
        """Background task for daily retention cleanup."""
        try:
            from services.retention_service import retention_service

            register_periodic("retention-cleanup", 24 * 60 * 60, first_due_s=60)
            # Wait a bit before first cleanup (allow system to fully start)
            await asyncio.sleep(60)  # Wait 60 seconds after startup

            main_logger.info("Starting retention cleanup scheduler (runs daily)")

            while True:
                try:
                    main_logger.info("Running scheduled retention cleanup...")
                    # Worker thread: the sweep does file I/O and batched DB
                    # deletes — it must never block the event loop.
                    stats = await asyncio.to_thread(
                        retention_service.cleanup_old_recordings
                    )
                    main_logger.info(f"Retention cleanup completed: {stats}")
                    mark_success("retention-cleanup")
                except Exception as e:
                    main_logger.error(f"Retention cleanup failed: {e}", exc_info=True)

                # Wait 24 hours before next cleanup
                await asyncio.sleep(24 * 60 * 60)
        except Exception as e:
            main_logger.error(f"Retention cleanup scheduler failed: {e}", exc_info=True)

    spawn_background(background_retention_cleanup(),
                     name="retention-cleanup")

    # Postgres upkeep (#1218): an unclean shutdown resets the statistics
    # autovacuum runs from, and a big table can then go weeks unvacuumed —
    # every search count reads the heap and the first search after idle
    # took 18 s on a live site. At startup: autovacuum tuning on the
    # append-heavy tables, then a vacuum of any big table whose stats look
    # reset. Then once a day: vacuum the big tables anyway. All in a worker
    # thread; a no-op off Postgres.
    async def background_db_maintenance():
        try:
            from core.database import engine as _engine
            from services import db_maintenance_service as dbm

            register_periodic("db-maintenance", 24 * 60 * 60, first_due_s=30)
            await asyncio.sleep(30)  # let startup's own DB work finish first
            await asyncio.to_thread(dbm.run_startup, _engine)
            mark_success("db-maintenance")
            while True:
                await asyncio.sleep(24 * 60 * 60)
                try:
                    await asyncio.to_thread(dbm.nightly_maintenance, _engine)
                    mark_success("db-maintenance")
                except Exception as e:
                    main_logger.error(f"Nightly DB maintenance failed: {e}", exc_info=True)
        except Exception as e:
            main_logger.error(f"DB maintenance scheduler failed: {e}", exc_info=True)

    spawn_background(background_db_maintenance(), name="db-maintenance")

    # Disk-pressure loop: a near-full disk cannot wait for the daily sweep —
    # MediaMTX simply fails to write once space runs out. Every 5 minutes:
    # one cheap disk_usage check, and only when below min_free_space_gb an
    # oldest-first batched purge (with hysteresis) in a worker thread.
    async def background_disk_pressure():
        try:
            from services.event_bus_service import publish_system_alert
            from services.retention_service import retention_service

            # One pass purges until the disk is back under its limit: up to
            # 200 batches of 500 files, which on a slow or network disk can
            # run far past three 5-minute intervals. Two hours, so a purge
            # that is working is not reported as a loop that stopped, at the
            # moment the disk is full and the alert would mislead most.
            register_periodic("disk-pressure", 5 * 60, first_due_s=120,
                              stale_after_s=2 * 3600)
            await asyncio.sleep(120)
            while True:
                try:
                    stats = await asyncio.to_thread(
                        retention_service.check_disk_pressure
                    )
                    # A pass that could not reach its target and had nothing
                    # it may delete is not announced: the state is one
                    # edge-triggered disk_purge_exhausted event and a line
                    # on the dashboard, not an alert every five minutes.
                    if stats and not stats.get("idle"):
                        main_logger.warning(f"Disk-pressure purge: {stats}")
                        # The purge thread persisted the SystemEvent rows;
                        # publish the live bus copy from async context.
                        await publish_system_alert(
                            alert_type="disk_pressure_purge",
                            state=None,
                            severity="critical" if stats.get("exhausted")
                            else "warning",
                            payload={
                                "description": (
                                    "Disk pressure purge deleted "
                                    f"{stats.get('deleted_files', 0)} files"
                                ),
                                **{
                                    k: v
                                    for k, v in stats.items()
                                    if isinstance(v, (int, float, bool))
                                },
                            },
                        )
                    mark_success("disk-pressure")
                except Exception as e:
                    main_logger.error(f"Disk pressure check failed: {e}", exc_info=True)
                await asyncio.sleep(5 * 60)
        except Exception as e:
            main_logger.error(f"Disk pressure scheduler failed: {e}", exc_info=True)

    spawn_background(background_disk_pressure(), name="disk-pressure")

    # Host resource monitor: CPU/RAM/disk sampling + edge-triggered alerts
    # (system_events + live bus). 15s cadence; work runs in a worker thread.
    async def background_system_monitor():
        try:
            from services.system_monitor_service import (
                SAMPLE_INTERVAL_SECONDS,
                STARTUP_DELAY_SECONDS,
                get_system_monitor,
            )

            monitor = get_system_monitor()
            register_periodic("system-monitor", SAMPLE_INTERVAL_SECONDS,
                              first_due_s=STARTUP_DELAY_SECONDS)
            await asyncio.sleep(STARTUP_DELAY_SECONDS)
            main_logger.info("Starting system resource monitor (15s cadence)")
            while True:
                try:
                    await monitor.run_once()
                    mark_success("system-monitor")
                except Exception as e:
                    main_logger.error(f"System monitor pass failed: {e}", exc_info=True)
                await asyncio.sleep(SAMPLE_INTERVAL_SECONDS)
        except Exception as e:
            main_logger.error(f"System monitor scheduler failed: {e}", exc_info=True)

    spawn_background(background_system_monitor(), name="system-monitor")

    # Background-task health: a loop above (or a supervised consumer below)
    # that died, wedged or keeps crashing becomes one edge-triggered
    # critical system alert, instead of one log line nobody reads. Reads an
    # in-memory record once a minute; writes only when health changes.
    async def background_task_health_watch():
        async def _loop():
            from services import task_health_watch as thw
            from services.event_bus_service import publish_system_alert

            # Its own health is the consumer record run_consumer_forever
            # keeps (restarts); it is not registered as periodic too, which
            # would give two records the same alert type.
            while True:
                await asyncio.sleep(thw.CHECK_INTERVAL_S)
                rows = await asyncio.to_thread(thw.check_once)
                for row in rows:
                    # A recovery is good news: info, not a second warning.
                    log = (main_logger.warning if row["event_state"] == "active"
                           else main_logger.info)
                    log(row["description"] or row["event_type"])
                    # The row is already stored (Alerts page); the live copy
                    # and the integrations send are best-effort and must
                    # never take the checker down.
                    try:
                        await publish_system_alert(
                            alert_type=row["event_type"],
                            state=row["event_state"],
                            severity=row["severity"],
                            payload={"description": row["description"],
                                     **(row.get("data") or {})},
                        )
                    except Exception as e:
                        main_logger.warning(f"Task alert publish failed: {e}")
                    # After the toast: a slow mail server must not delay it.
                    try:
                        await thw.notify_integrations(row)
                    except Exception as e:
                        main_logger.warning(f"Task alert integration notify failed: {e}")

        await run_consumer_forever("Task health watch", _loop)

    spawn_background(background_task_health_watch(), name="task-health-watch")

    # OpenNVR updates: results and newly found versions become host-level
    # alerts like the monitor's (services/update_notifier.py).
    from services.update_notifier import run_forever as _update_notifier

    spawn_background(_update_notifier(), name="update-notifier")

    # Licensed apps: their verdict is asked for again once a day, so a
    # licence an app has since withdrawn stops working (services/licence_recheck.py).
    from services.licence_recheck import run_forever as _licence_recheck

    spawn_background(_licence_recheck(), name="licence-recheck")

    # Recording-health watchdog: surfaces "camera silently stopped recording"
    # as a camera event within minutes instead of being discovered days later.
    async def background_recording_watchdog():
        try:
            from services.event_bus_service import publish_camera_event
            from services.recording_watchdog import (
                CHECK_INTERVAL_SECONDS,
                EVENT_TYPE as STALL_EVENT_TYPE,
                check_recording_health,
            )
            from services.stall_reconnect import run_pass as reconnect_stalled

            register_periodic("recording-watchdog", CHECK_INTERVAL_SECONDS,
                              first_due_s=180)
            await asyncio.sleep(180)  # let cameras provision + first segments land
            while True:
                try:
                    result = await asyncio.to_thread(check_recording_health)
                    mark_success("recording-watchdog")
                    # Publish stall/recovery transitions live — the DB row
                    # alone only surfaces on the next manual page load.
                    for t in result.get("transitions", []):
                        await publish_camera_event(
                            camera_id=t["camera_id"],
                            event_type=STALL_EVENT_TYPE,
                            payload={
                                "state": t["event_state"],
                                "description": t["description"],
                                "camera_name": t.get("camera_name"),
                            },
                        )
                    # Connected but sending no video: dial the camera again.
                    await reconnect_stalled(result.get("stalled_cameras", []))
                except Exception as e:
                    main_logger.error(f"Recording watchdog failed: {e}", exc_info=True)
                await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        except Exception as e:
            main_logger.error(f"Recording watchdog scheduler failed: {e}", exc_info=True)

    spawn_background(background_recording_watchdog(),
                     name="recording-watchdog")

    # Apps-bus link watchdog: the apps bus is a leaf of the platform bus
    # and every app alert crosses that one link. When it is down both
    # servers look healthy and alerts just stop — so core checks
    # nats-apps' /leafz itself and raises an inbox alert if the link is
    # gone for more than a couple of minutes.
    async def background_apps_bus_watch():
        try:
            from services import apps_bus_watch

            url = apps_bus_watch.monitor_url(settings.nats_apps_url,
                                             settings.nats_apps_monitor_url)
            if not url:
                return
            register_periodic("apps-bus-watch", apps_bus_watch.CHECK_INTERVAL_S,
                              first_due_s=30)
            await asyncio.sleep(30)  # let nats-apps come up and dial the leaf
            while True:
                try:
                    await asyncio.to_thread(apps_bus_watch.check_once, url)
                    mark_success("apps-bus-watch")
                except Exception as e:
                    main_logger.error(f"Apps-bus watch failed: {e}", exc_info=True)
                await asyncio.sleep(apps_bus_watch.CHECK_INTERVAL_S)
        except Exception as e:
            main_logger.error(f"Apps-bus watch scheduler failed: {e}", exc_info=True)

    spawn_background(background_apps_bus_watch(), name="apps-bus-watch")

    # Recordings-index reconciler: startup backfill of the recordings table
    # from the on-disk archive, then a periodic recent-window convergence
    # pass. Keeps the DB (the listing/timeline source of truth) honest even
    # across backend downtime and manual file deletion.
    async def background_recording_reconciler():
        try:
            from services.recording_reconciler import run_reconciler_loop

            await run_reconciler_loop()
        except Exception as e:
            main_logger.error(f"Recording reconciler failed: {e}", exc_info=True)

    spawn_background(background_recording_reconciler(),
                     name="recording-reconciler")

    # RFC-0002 Phase 0: consume plate.recognized.v1 from the bus and write
    # plate_text onto timeline rows — producer-independent (EVENT_CONTRACTS.md
    # convergence). No NATS_URL / no nats-py degrades to the enrichment
    # fallback's synchronous writes; the loop itself never raises.
    async def background_plate_event_consumer():
        async def _loop():
            from services.plate_event_consumer import run_consumer_loop

            await run_consumer_loop()

        await run_consumer_forever("Plate event consumer", _loop)

    spawn_background(background_plate_event_consumer(),
                     name="plate-event-consumer")

    # Occupancy history: consume occupancy.changed.v1 samples into the
    # history store (EVENT_CONTRACTS.md). Same best-effort posture.
    async def background_occupancy_event_consumer():
        async def _loop():
            from services.occupancy_event_consumer import run_consumer_loop

            await run_consumer_loop()

        await run_consumer_forever("Occupancy consumer", _loop)

    spawn_background(background_occupancy_event_consumer(),
                     name="occupancy-event-consumer")

    # Vehicle tracks: consume vehicle.pose.v1 (drones, ROVs, robots) into
    # the vehicle cameras' tracks (EVENT_CONTRACTS.md). Same posture.
    async def background_vehicle_pose_consumer():
        async def _loop():
            from services.vehicle_pose_consumer import run_consumer_loop

            await run_consumer_loop()

        await run_consumer_forever("Vehicle pose consumer", _loop)

    spawn_background(background_vehicle_pose_consumer(), name="vehicle-pose-consumer")

    # Agentic Workflows (RFC #620): app alerts start the workflows they
    # trigger. Same best-effort posture as the consumers above.
    async def background_workflow_engine():
        from workflows.consumer import run_consumer_loop, start_engine

        engine = await asyncio.to_thread(start_engine)
        from workflows.consumer import sweep_timeouts

        spawn_background(sweep_timeouts(engine), name="workflow-approval-timeouts")
        from workflows.telegram import TelegramApprovals

        # Ask a person answered from Telegram: polled, so no open port.
        spawn_background(TelegramApprovals(engine).run(), name="workflow-telegram-approvals")

        async def _loop():
            await run_consumer_loop(engine)

        await run_consumer_forever("Workflow engine", _loop)

    spawn_background(background_workflow_engine(), name="workflow-engine")

    # Live detection overlay: bridge Tier-0 tracks (NATS) onto the
    # in-process bus so /events/ws can stream normalized boxes to the
    # browser. Same best-effort posture: no bus → no overlay, never a
    # failed boot.
    async def background_tier0_track_consumer():
        async def _loop():
            from services.tier0_track_consumer import run_consumer_loop

            await run_consumer_loop()

        await run_consumer_forever("Tier-0 track consumer", _loop)

    spawn_background(background_tier0_track_consumer(),
                     name="tier0-track-consumer")

    # Live state (HA-110): Tier-0 sends nothing when nothing is detected,
    # so a quiet camera is noticed by this sweeper, not by a frame.
    async def background_live_state_sweeper():
        async def _loop():
            from services.tier0_track_consumer import run_live_state_sweeper

            await run_live_state_sweeper()

        await run_consumer_forever("live-state sweeper", _loop)

    spawn_background(background_live_state_sweeper(), name="live-state-sweeper")

    # Detection boxes kept for playback: the consumer above queues each
    # overlay frame; this writes them next to the recordings.
    async def background_track_history_writer():
        async def _loop():
            from services.track_history import run_writer

            await run_writer()

        await run_consumer_forever("track history writer", _loop)

    spawn_background(background_track_history_writer(), name="track-history-writer")

    # Server-described entities (HA-114): one resolver for the site.
    async def background_entity_states():
        async def _loop():
            from services.entity_state_publisher import run_forever

            await run_forever()

        await run_consumer_forever("entity-state publisher", _loop)

    spawn_background(background_entity_states(), name="entity-state-publisher")

    # Time-limited access (RBAC P6-4): expired grants, extra roles and
    # overrides are removed, and audited, within half a minute.
    async def background_access_expiry():
        async def _loop():
            from services.access_expiry import run_forever

            await run_forever()

        await run_consumer_forever("access-expiry sweeper", _loop)

    spawn_background(background_access_expiry(), name="access-expiry-sweeper")

    # The camera graph (journey_transition_learning, on by default).
    # learn_transitions had no caller outside its tests, so
    # camera_transitions was empty on every deployment and every
    # cross-camera route fell back to "no learned route between these
    # cameras yet" — scored on time alone, which is the weakest answer
    # the feature can give. Nothing about it was broken; nobody had ever
    # run it.
    #
    # Nightly and FULL (never `since`): a windowed scan writes that
    # window's counts over the totals, and only a full scan may prune an
    # edge the site no longer supports. In a worker thread, because it is
    # a synchronous scan of every plate and face claim and must not block
    # the event loop — the same rule the retention sweep above follows.
    async def background_transition_learning():
        try:
            from core.config import settings

            if not getattr(settings, "journey_transition_learning", True):
                return

            def _learn() -> int:
                from core.database import SessionLocal
                from services.journey import learn_transitions

                db = SessionLocal()
                try:
                    return learn_transitions(db)
                finally:
                    db.close()

            # After the first enrichment has had a chance to write some
            # claims; an empty first pass would prune a graph learned
            # before the restart.
            await asyncio.sleep(900)
            while True:
                try:
                    edges = await asyncio.to_thread(_learn)
                    main_logger.info(
                        "Camera graph relearned: %s edges", edges)
                except Exception as e:  # noqa: BLE001
                    main_logger.error(f"Camera graph learning failed: {e}",
                                      exc_info=True)
                await asyncio.sleep(24 * 60 * 60)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            main_logger.error(f"Camera graph scheduler failed: {e}",
                              exc_info=True)

    spawn_background(background_transition_learning(),
                     name="camera-graph-learning")

    # Back catalogue (off by default; the switch is Footage Search →
    # Configure → Backfill history, EVENTS_ENRICHMENT_BACKFILL=true forces
    # it on; the loop below waits until one of them says so): the two
    # enrichers run off the INGEST path, so every visit recorded before
    # they shipped has a row in events and nothing in event_text or
    # visit_descriptors — and the first search an operator runs after
    # upgrading is against yesterday, which returns nothing. This walks
    # history newest-first and hands each visit to the SAME enricher.
    # When history is done it stays on as a slow catch-up for the visits
    # the enrichment gate dropped under load (#583) — the one path that
    # makes "described later" true — so it is long-lived now, but still
    # spawned directly: a pass that fails is logged and the next one
    # runs, which is all a supervisor would do.
    async def background_enrichment_backfill():
        try:
            from services.enrichment_backfill import run_backfill_loop

            # After the first cameras and skill assignments have settled:
            # reading the gate against a half-provisioned assignment table
            # would answer "not assigned" and skip visits that qualify.
            await asyncio.sleep(180)
            await run_backfill_loop()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            main_logger.error(f"Enrichment backfill failed: {e}", exc_info=True)

    spawn_background(background_enrichment_backfill(),
                     name="enrichment-backfill")

    # The requested lane: visits a search asked about, described now
    # rather than whenever the backfill reaches them (#583). One worker,
    # in order, through the same enrichers and the same governor.
    async def background_enrichment_requests():
        try:
            from services.enrichment_requests import run_requests_worker

            await run_requests_worker()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            main_logger.error(f"Enrichment requests worker failed: {e}", exc_info=True)

    spawn_background(background_enrichment_requests(),
                     name="enrichment-requests")

    # Home Assistant MQTT discovery (HA-402): one bridge per enabled MQTT
    # integration with discovery on. No integration, nothing runs.
    async def background_mqtt_bridges():
        try:
            from services.ha_mqtt_discovery import manager

            await manager.reload()
        except Exception as e:  # never block startup on a broker
            main_logger.error(f"MQTT bridges not started: {e}")

    spawn_background(background_mqtt_bridges(), name="mqtt-bridges")

    # Operator alert inbox: consume opennvr.alerts.> (the SDK apps'
    # NatsAlertChannel) into app_alerts so the UI bell can ring and
    # acknowledge. Same best-effort posture — no bus, no inbox, no crash.
    async def background_alerts_inbox_consumer():
        async def _loop():
            from services.alerts_inbox import run_consumer_loop

            await run_consumer_loop()

        await run_consumer_forever("Alerts inbox consumer", _loop)

    spawn_background(background_alerts_inbox_consumer(),
                     name="alerts-inbox-consumer")

    # Start camera connectivity reconciler — safety net for the MediaMTX
    # runOnReady/runOnNotReady hooks (catches missed hooks and restarts of
    # either process). The loop delays its first pass internally so startup
    # provisioning can settle.
    try:
        from services.camera_status_service import get_camera_status_service

        camera_status_task = asyncio.create_task(
            get_camera_status_service().reconcile_loop()
        )
        main_logger.info("Camera status reconciler started")
    except Exception as e:
        camera_status_task = None
        main_logger.error(f"Failed to start camera status reconciler: {e}")

    # A step of the system clock (late NTP on a board with no RTC, or an
    # admin setting the time) leaves running streams recording with the
    # old time; reconnect them and audit the step (issue #1023).
    if settings.mediamtx_admin_api:
        from services.clock_jump import watch_clock_jumps

        spawn_background(watch_clock_jumps(), name="clock-jump-watch")

    # Cloud pushes that were running before the restart start again. They
    # live only in this process, so without this every push stayed stopped
    # after an update or a power cut until someone pressed Start.
    async def _resume_cloud_streams() -> None:
        try:
            from core.database import SessionLocal
            from services.cloud_streaming_service import resume_enabled_streams

            db = SessionLocal()
            try:
                await resume_enabled_streams(db)
            finally:
                db.close()
        except Exception as e:
            main_logger.error(f"Failed to resume cloud streams: {type(e).__name__}")

    spawn_background(_resume_cloud_streams(), name="cloud-stream-resume")

    # FFmpeg-based RTSP proxy/recorder startup removed

    yield

    # Shutdown
    main_logger.info("Shutting down FastAPI application...")

    # Stop the cloud pushes. Each is an FFmpeg child that does not end with
    # this process: left alone it keeps pushing with nothing tracking it,
    # and the next start would run a second one beside it (issue #1468).
    try:
        from services.cloud_streaming_service import CloudStreamingService

        await CloudStreamingService.get_instance().shutdown()
    except Exception as e:
        main_logger.error(f"Error stopping cloud streams: {type(e).__name__}")

    try:
        from services.ha_mqtt_discovery import manager as mqtt_manager

        await mqtt_manager.stop()
    except Exception as e:
        main_logger.error(f"Error stopping MQTT bridges: {e}")

    # Stop all running inference tasks
    try:
        from services.inference_manager import get_inference_manager

        inference_manager = get_inference_manager()
        await inference_manager.stop_all()
        main_logger.info("All inference tasks stopped")
    except Exception as e:
        main_logger.error(f"Error stopping inference tasks: {e}")

    # Stop all camera event-stream subscriptions
    try:
        from services.camera_event_manager import get_camera_event_manager

        await get_camera_event_manager().stop_all()
        main_logger.info("All camera event subscriptions stopped")
    except Exception as e:
        main_logger.error(f"Error stopping camera event subscriptions: {e}")

    # Close the shared MediaMTX async HTTP client
    try:
        from services import mediamtx_client

        await mediamtx_client.aclose()
    except Exception as e:
        main_logger.error(f"Error closing MediaMTX client: {e}")

    # Stop the camera connectivity reconciler
    if camera_status_task is not None:
        camera_status_task.cancel()

    # FFmpeg-based RTSP proxy/recorder cleanup removed


# Create FastAPI application
app = FastAPI(
    title="OpenNVR Surveillance System API",
    description="A comprehensive surveillance system API with user management, camera control, and recording management",
    version=__version__,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

_build_openapi = app.openapi


def _openapi_with_token_access() -> dict:
    """FastAPI's schema, plus whether an API token can call each operation."""
    from services.api_tokens import annotate_openapi

    if app.openapi_schema is not None:
        return app.openapi_schema
    return annotate_openapi(_build_openapi())


app.openapi = _openapi_with_token_access

# Configure CORS middleware with security-hardened settings
# Parse comma-separated origins from config
cors_origins = [
    origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,  # Whitelist specific origins only
    allow_credentials=True,
    allow_methods=[
        "GET",
        "POST",
        "PUT",
        "DELETE",
        "PATCH",
        "OPTIONS",
    ],  # Explicit methods
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "Origin",
        "X-Requested-With",
        # Lets a browser client (e.g. a Home Assistant card) tag its request
        # so the resulting audit row can be traced back to it.
        "X-Correlation-Id",
    ],  # Explicit headers
    expose_headers=[
        "Content-Range", "Accept-Ranges", "Content-Length",
        "X-Correlation-Id", "X-Request-ID",
    ],
)

# Compress text responses (JSON, HTML, JS/CSS when served by uvicorn directly).
# Selective: media-plane paths (HLS byte-ranges, clip export) pass through
# untouched — video is already compressed and gzipping it wastes CPU on the
# hottest request path.
from middleware.compression import SelectiveGZipMiddleware

app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024)

# Device firewall — refuse API access from unapproved client IPs. Added before
# request logging so RequestLogging (added last = outermost) still records
# blocked attempts.
from middleware.device_firewall import DeviceFirewallMiddleware

app.add_middleware(DeviceFirewallMiddleware)

# Add request logging middleware
app.add_middleware(RequestLoggingMiddleware)


# HTTPException handler (preserve proper status codes like 401/403/404)
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    from utils.url_redaction import redact_signed_media_path, redact_url_query

    main_logger.log_action(
        "http.exception",
        message=f"HTTP Exception: {exc.status_code} - {exc.detail}",
        extra_data={
            "status_code": exc.status_code,
            "detail": exc.detail,
            # Same redaction as the request log: a signed media URL (HA-112)
            # is a bearer credential in the path, and a 403/404 for one
            # (expired, or a resource that vanished) lands here.
            "url": redact_signed_media_path(redact_url_query(str(request.url))),
            "method": request.method,
        },
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    from core.http_errors import http_exception_response

    return http_exception_response(exc)


# Global exception handler (catch-all)
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Global exception handler for unhandled errors."""
    main_logger.error(
        f"Unhandled exception: {type(exc).__name__}: {exc}",
        extra={
            "url": str(request.url),
            "method": request.method,
            "ip_address": request.client.host if request.client else None,
            "user_agent": request.headers.get("user-agent"),
            "exception_type": type(exc).__name__,
        },
        exc_info=True,
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Health check endpoint
@app.get("/health")
async def health_check():
    """Health check endpoint.

    ``commit`` is the git commit the image was built from (Dockerfile
    GIT_COMMIT; null for a local build without it): the updater checks it,
    since every build between two releases carries the same ``version``.

    503 until this process has initialised the database schema (#1091):
    Docker's healthcheck, ``depends_on: service_healthy``, the installer and
    the updater all read this, and a core with no schema has no admin. It
    does not query the database on each probe: a database that goes away
    later shows up on the requests that need it.
    """
    body = {
        "status": "healthy",
        "service": "OpenNVR Surveillance System API",
        "version": __version__,
        "commit": os.environ.get("OPENNVR_BUILD_COMMIT") or None,
    }
    if not schema_ready():
        return JSONResponse(status_code=503, content={
            **body, "status": "starting", "database": "not initialised",
            "detail": "the database schema has not been set up; see core's log",
        })
    return body


# JWKS endpoint for MediaMTX JWT validation
@app.get("/.well-known/jwks.json")
async def get_jwks():
    """
    JWKS (JSON Web Key Set) endpoint for MediaMTX JWT authentication.

    MediaMTX fetches public keys from this endpoint to validate JWTs.
    This enables the backend to be the sole authority for stream access.
    """
    from services.mediamtx_jwt_service import MediaMtxJwtService

    return MediaMtxJwtService.get_jwks()


# Include routers
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(mfa_router.router, prefix=settings.api_prefix)
app.include_router(sso.router, prefix=settings.api_prefix)
app.include_router(auth_settings.router, prefix=settings.api_prefix)
app.include_router(users.router, prefix=settings.api_prefix)
app.include_router(delegation_router.router, prefix=settings.api_prefix)
app.include_router(cameras.router, prefix=settings.api_prefix)
app.include_router(camera_settings.router, prefix=settings.api_prefix)
app.include_router(internal_camera_agent.router, prefix=settings.api_prefix)
# The app platform door (snapshot, recordings, plates, alerts, state) —
# app-key scoped; see routers/app_platform.py and docs/APP_PLATFORM.md.
app.include_router(app_platform.router, prefix=settings.api_prefix)
# Installed plugins that own cameras (services/pro_features.py): their own
# app key only. See routers/provider_api.py.
app.include_router(provider_api.router, prefix=settings.api_prefix)
# A plugin-provided feature's API paths, forwarded while it is installed and
# licensed (routers/pro_gateway.py); 402 with what it takes otherwise.
app.include_router(pro_gateway.router)
app.include_router(timeline_events.router, prefix=settings.api_prefix)
app.include_router(search.router, prefix=settings.api_prefix)
app.include_router(alerts_inbox.router, prefix=settings.api_prefix)
app.include_router(streams.router, prefix=settings.api_prefix)
app.include_router(host_agent_router.router, prefix=settings.api_prefix)
app.include_router(webcams_router.router, prefix=settings.api_prefix)
app.include_router(camera_config.router, prefix=settings.api_prefix)
app.include_router(roles.router, prefix=settings.api_prefix)
app.include_router(permissions.router, prefix=settings.api_prefix)
app.include_router(password_policy.router, prefix=settings.api_prefix)
app.include_router(security.router, prefix=settings.api_prefix)
app.include_router(webrtc.router, prefix=settings.api_prefix)
app.include_router(window_settings.router, prefix=settings.api_prefix)
app.include_router(tours.router, prefix=settings.api_prefix)
app.include_router(system_update.router, prefix=settings.api_prefix)
app.include_router(device_firewall.router, prefix=settings.api_prefix)
app.include_router(media_source.router, prefix=settings.api_prefix)
app.include_router(mediamtx_admin.router, prefix=settings.api_prefix)
app.include_router(mediamtx_hooks.router, prefix=settings.api_prefix)
app.include_router(audit_logs.router, prefix=settings.api_prefix)
app.include_router(api_tokens_router.router, prefix=settings.api_prefix)
app.include_router(zones_router.router, prefix=settings.api_prefix)
app.include_router(masks_router.router, prefix=settings.api_prefix)
app.include_router(detection_settings_router.router, prefix=settings.api_prefix)
app.include_router(evidence_escalation_router.router, prefix=settings.api_prefix)
app.include_router(live_state_router.router, prefix=settings.api_prefix)
app.include_router(media_router.router, prefix=settings.api_prefix)
app.include_router(site_mode_router.router, prefix=settings.api_prefix)
app.include_router(entities_router.router, prefix=settings.api_prefix)
app.include_router(search_router.router, prefix=settings.api_prefix)
app.include_router(recordings.router, prefix=settings.api_prefix)
app.include_router(orphaned_recordings.router, prefix=settings.api_prefix)
app.include_router(
    onvif_router.router,
    prefix=settings.api_prefix,
    dependencies=[Depends(get_current_active_user)],
)
app.include_router(network_router.router, prefix=settings.api_prefix)
app.include_router(integrations.router, prefix=settings.api_prefix)
app.include_router(cloud_router.router, prefix=settings.api_prefix)
app.include_router(cloud_streaming.router, prefix=settings.api_prefix)
app.include_router(firmware_router.router, prefix=settings.api_prefix)
app.include_router(ai_models.router, prefix=settings.api_prefix)
# The AI adapter catalog — which models a deployment can install
# (server/config/adapters_index.yml, docs/CONTRIBUTING_ADAPTERS.md).
app.include_router(adapters_catalog.router, prefix=settings.api_prefix)
app.include_router(ai_model_management.router, prefix=settings.api_prefix)
app.include_router(ai_detection_results.router, prefix=settings.api_prefix)
app.include_router(apps.router, prefix=settings.api_prefix)
# RFC-0002 Phase 1: the skills registry — index over adapters, apps,
# assignments (Phase 2) and health. GET /api/v1/skills.
app.include_router(skills_router.router, prefix=settings.api_prefix)
app.include_router(cloud_providers.router, prefix=settings.api_prefix)
app.include_router(cloud_inference.router, prefix=settings.api_prefix)
app.include_router(compliance.router, prefix=settings.api_prefix)
# Who can do what, and why (RBAC P6-2), under audit.view.
app.include_router(access_report.router, prefix=settings.api_prefix)
# Named sets of cameras that roles and people reach per tier (RBAC P6-1).
app.include_router(camera_groups.router, prefix=settings.api_prefix)
app.include_router(footage_requests.router, prefix=settings.api_prefix)

app.include_router(
    suricata_logs,
    prefix=settings.api_prefix,
    # Intrusion-detection logs are network security data (RBAC P3).
    dependencies=[Depends(RequirePermission("network.view"))],
)
app.include_router(
    suricata_stream,
    prefix=settings.api_prefix,
    # Intrusion-detection logs are network security data (RBAC P3).
    dependencies=[Depends(RequirePermission("network.view"))],
)
app.include_router(system, prefix=settings.api_prefix)
app.include_router(events_router, prefix=settings.api_prefix)
app.include_router(occupancy_router.router, prefix=settings.api_prefix)
app.include_router(vehicles_router.router, prefix=settings.api_prefix)
app.include_router(workflows_router.router, prefix=settings.api_prefix)
app.include_router(approvals_router.router, prefix=settings.api_prefix)


# =============================================================================
# Frontend Static Files Serving (SPA Support)
# =============================================================================
# Determine path to frontend build (dist)
# In Docker: /app/app/dist
# Local: ../app/dist (relative to server/main.py)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIST = os.path.join(BASE_DIR, "app", "dist")

if os.path.exists(FRONTEND_DIST):
    main_logger.info(f"Serving frontend from {FRONTEND_DIST}")

    # Mount /assets explicitly (Vite default output folder). Vite emits
    # content-hashed filenames, so these are immutable: tell the browser to
    # cache them for a year and never revalidate. A new deploy changes the
    # hash, which changes the URL, so stale caches can't survive an update.
    class ImmutableStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope):
            response = await super().get_response(path, scope)
            if response.status_code == 200:
                response.headers["Cache-Control"] = (
                    "public, max-age=31536000, immutable"
                )
            return response

    if os.path.exists(os.path.join(FRONTEND_DIST, "assets")):
        app.mount(
            "/assets",
            ImmutableStaticFiles(directory=os.path.join(FRONTEND_DIST, "assets")),
            name="assets",
        )

    # Serve other static files (logos, manifest.json, robots.txt) from the root of /dist
    # We do this manually to avoid conflict with the SPA catch-all route.
    @app.get("/{file_path:path}")
    async def serve_static_or_spa(file_path: str):
        # 1. API routes are already handled above (FastAPI checks them first).

        # 2. Check if a physical file exists at the requested path in build/dist
        #    (This handles /logo.png, /manifest.json, /favicon.ico).
        #
        #    SECURITY: os.path.join happily escapes FRONTEND_DIST when
        #    file_path contains ``..`` segments or is absolute, and FileResponse
        #    would then serve arbitrary files (.env, JWT signing keys, DB creds)
        #    to an unauthenticated client. Resolve the path (collapsing ``..``
        #    and symlinks) and require it to stay inside FRONTEND_DIST before
        #    serving; anything that escapes falls through to the SPA index.
        dist_root = os.path.realpath(FRONTEND_DIST)
        requested = os.path.realpath(os.path.join(dist_root, file_path))
        if os.path.isfile(requested) and (
            requested == dist_root or requested.startswith(dist_root + os.sep)
        ):
            return FileResponse(requested)

        # 3. If no file found (or the path escaped the build dir), and it's not
        #    an API route, assume it's a client-side route
        #    (e.g. /dashboard, /login) -> Serve index.html.
        #    no-cache (revalidate, not "never store") so a new deploy's
        #    index.html — and with it the new hashed asset URLs — is picked
        #    up immediately.
        return FileResponse(
            os.path.join(dist_root, "index.html"),
            headers={"Cache-Control": "no-cache"},
        )

else:
    main_logger.warning(
        f"Frontend build not found at {FRONTEND_DIST}. Serving API-only mode."
    )

    @app.get("/")
    def root():
        return {
            "message": "OpenNVR API is running (Frontend not found)",
            "docs": "/docs",
        }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
        timeout_graceful_shutdown=5,
    )
