# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A delete whose path is already gone counts as a successful teardown (#926).

MediaMTX answers 404 ``path configuration not found`` when the path to delete
no longer exists. For a delete that is the goal already met, so
``unprovision_path`` must report ``ok`` rather than ``error``. A real failure
(500) must still report ``error``.
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "sqlite:///./_unprovision_404_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from services import mediamtx_admin_service  # noqa: E402
from services.mediamtx_admin_service import MediaMtxAdminService  # noqa: E402
from core.config import settings  # noqa: E402


@pytest.fixture
def admin_api(monkeypatch):
    monkeypatch.setattr(settings, "mediamtx_admin_api", "http://mediamtx.test/v3")
    monkeypatch.setattr(MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    # The pause before the second delete attempt: recorded, not waited.
    pauses: list[float] = []

    async def no_wait(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(mediamtx_admin_service.asyncio, "sleep", no_wait)
    monkeypatch.pauses = pauses
    return monkeypatch


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client_with(monkeypatch, handler):
    def factory(**kwargs):
        kwargs.pop("transport", None)
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def test_unprovision_path_404_is_success_and_500_is_error(admin_api):
    import asyncio

    def gone(request):
        return httpx.Response(
            404, json={"error": "path configuration not found"}
        )

    _client_with(admin_api, gone)
    result = asyncio.run(MediaMtxAdminService.unprovision_path(9, "0.0.0.0"))
    assert result["http_status"] == 404
    assert result["status"] == "ok", f"expected ok, got {result['status']!r}"
    assert result["sub_http_status"] == 404

    def broken(request):
        return httpx.Response(500, json={"error": "boom"})

    _client_with(admin_api, broken)
    result = asyncio.run(MediaMtxAdminService.unprovision_path(9, "0.0.0.0"))
    assert result["status"] == "error"


def test_unprovision_path_other_404_stays_error(admin_api):
    import asyncio

    def wrong_route(request):
        return httpx.Response(404, text="404 page not found")

    _client_with(admin_api, wrong_route)
    result = asyncio.run(MediaMtxAdminService.unprovision_path(9, "0.0.0.0"))
    assert result["http_status"] == 404
    assert result["status"] == "error", f"expected error, got {result['status']!r}"


NOT_FOUND = {"error": "path configuration not found"}


def _mediamtx(admin_api, *, deletes, present_after=()):
    """A MediaMTX whose main-path DELETE answers come from ``deletes`` in
    order (an int status, or an exception to raise), and whose path is still
    configured after the delete attempts numbered in ``present_after``
    (1-based). Returns the calls it saw."""
    calls: list[tuple[str, str]] = []
    answers = list(deletes)

    def handler(request):
        path = request.url.path
        calls.append((request.method, path.rsplit("/", 1)[-1]))
        if path.endswith("-sub"):
            return httpx.Response(404, json=NOT_FOUND)
        if request.method == "DELETE":
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return httpx.Response(answer, json={} if answer < 400 else {"error": "reload in progress"})
        tried = sum(1 for m, p in calls if m == "DELETE" and p == "cam-9")
        if tried in present_after:
            return httpx.Response(200, json={"name": "cam-9"})
        return httpx.Response(404, json=NOT_FOUND)

    _client_with(admin_api, handler)
    return calls


def _main_deletes(calls):
    return [c for c in calls if c == ("DELETE", "cam-9")]


def _unprovision():
    import asyncio

    return asyncio.run(MediaMtxAdminService.unprovision_path(9, "0.0.0.0"))


def test_an_already_gone_path_is_a_success_in_mediamtx_1_15_wording(admin_api):
    """Measured on MediaMTX 1.15.4: deleting a path that is not there
    answers 404 ``path not found``; only the config read says ``path
    configuration not found``. Matching the delete's text on the second
    wording reported every already-gone path as a failed teardown."""
    calls: list[tuple[str, str]] = []

    def handler(request):
        calls.append((request.method, request.url.path.rsplit("/", 1)[-1]))
        if request.method == "DELETE":
            return httpx.Response(404, json={"error": "path not found"})
        return httpx.Response(404, json=NOT_FOUND)

    _client_with(admin_api, handler)
    result = _unprovision()
    assert result["status"] == "ok" and result["http_status"] == 404
    assert len(_main_deletes(calls)) == 1 and admin_api.pauses == []      # no retry


def test_a_clean_delete_is_one_delete_one_check_and_no_pause(admin_api):
    calls = _mediamtx(admin_api, deletes=[200])
    result = _unprovision()
    assert result["status"] == "ok" and result["http_status"] == 200
    assert calls == [("DELETE", "cam-9"), ("GET", "cam-9"), ("DELETE", "cam-9-sub")]
    assert admin_api.pauses == []


def test_a_failed_delete_is_retried_after_a_pause(admin_api):
    """MediaMTX mid-reload answers 500 and keeps the path. A retry in the
    same instant meets the same reload, so the second try waits first."""
    calls = _mediamtx(admin_api, deletes=[500, 200], present_after=(1,))
    result = _unprovision()
    assert result["status"] == "ok" and result["http_status"] == 200
    assert len(_main_deletes(calls)) == 2
    assert admin_api.pauses == [mediamtx_admin_service._TEARDOWN_RETRY_PAUSE_S]


def test_a_path_that_survives_both_deletes_is_an_error_whatever_they_answered(admin_api):
    """#926 is exactly this: the delete call "worked" and the stream kept
    running and recording. Two 200s with the path still configured must not
    read as a clean teardown."""
    calls = _mediamtx(admin_api, deletes=[200, 200], present_after=(1, 2))
    result = _unprovision()
    assert result["status"] == "error"
    assert "still configured" in result["details"]["message"]
    assert len(_main_deletes(calls)) == 2                      # one retry, no loop


def test_a_delete_that_times_out_is_retried(admin_api):
    """A timeout during a reload raised straight out of the function: no
    retry, and the camera's stream stayed up."""
    boom = httpx.ReadTimeout("timed out")
    calls = _mediamtx(admin_api, deletes=[boom, 200], present_after=(1,))
    result = _unprovision()
    assert result["status"] == "ok"
    assert len(_main_deletes(calls)) == 2 and len(admin_api.pauses) == 1


def test_two_timeouts_with_the_path_still_there_reach_the_caller(admin_api):
    """Nothing answered: the caller hears the failure, as it always did."""
    boom = httpx.ReadTimeout("timed out")
    _mediamtx(admin_api, deletes=[boom, boom], present_after=(1, 2))
    with pytest.raises(httpx.ReadTimeout):
        _unprovision()


def test_a_delete_that_errors_but_removed_the_path_is_a_success(admin_api):
    """The answer was lost or wrong; the path is gone. That is the goal."""
    calls = _mediamtx(admin_api, deletes=[500])
    result = _unprovision()
    assert result["status"] == "ok"
    assert len(_main_deletes(calls)) == 1 and admin_api.pauses == []


def test_delete_orphan_camera_paths_sweeps_only_unmatched_prefixed_paths(admin_api):
    import asyncio

    admin_api.setattr(settings, "mediamtx_stream_prefix", "cam-")
    calls: list[tuple[str, str]] = []

    def handler(request):
        if request.method == "GET" and request.url.path.endswith("/config/paths/list"):
            page = int(request.url.params.get("page", "0"))
            items = (
                [
                    {"name": "cam-1"},
                    {"name": "cam-1-sub"},
                    {"name": "cam-8"},
                    {"name": "operator-manual"},
                ]
                if page == 0
                else [
                    {"name": "cam-8-sub"},
                    {"name": "cam-9"},
                    {"name": "cam-10"},
                ]
            )
            return httpx.Response(200, json={"pageCount": 2, "items": items})
        name = request.url.path.rsplit("/", 1)[-1]
        calls.append((request.method, name))
        if name == "cam-9":
            return httpx.Response(404, json=NOT_FOUND)
        if name == "cam-10":
            return httpx.Response(500, json={"error": "reload in progress"})
        return httpx.Response(200, json={})

    _client_with(admin_api, handler)
    result = asyncio.run(
        MediaMtxAdminService.delete_orphan_camera_paths({"cam-1", "cam-1-sub"})
    )
    assert result == {"deleted": ["cam-8", "cam-8-sub"], "failed": ["cam-10"]}
    assert calls == [
        ("DELETE", "cam-8"),
        ("DELETE", "cam-8-sub"),
        ("DELETE", "cam-9"),
        ("DELETE", "cam-10"),
    ]


def test_delete_orphan_camera_paths_noop_when_prefix_empty(admin_api):
    import asyncio

    admin_api.setattr(settings, "mediamtx_stream_prefix", "")
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, json={"pageCount": 1, "items": [{"name": "cam-1"}]})

    _client_with(admin_api, handler)
    result = asyncio.run(MediaMtxAdminService.delete_orphan_camera_paths(set()))
    assert result == {"deleted": [], "failed": []}
    assert not called


def test_auto_provision_sweeps_orphans_before_provisioning(monkeypatch):
    import asyncio
    from contextlib import contextmanager
    from datetime import UTC, datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.camera_source import SOURCE_PUBLISHER
    from core.database import Base
    from models import Camera, Role, User
    from services import mediamtx_startup_service as startup

    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    test_session = sessionmaker(bind=eng)
    with test_session() as db:
        role = Role(name="admin", description="test role")
        db.add(role)
        db.flush()
        owner = User(
            username="owner",
            email="owner@example.com",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            password_set=True,
            role_id=role.id,
        )
        db.add(owner)
        db.flush()
        active_rtsp = Camera(
            name="Active RTSP",
            ip_address="10.0.0.1",
            port=554,
            owner_id=owner.id,
            rtsp_url="rtsp://10.0.0.1/live",
            is_active=True,
            status="unknown",
        )
        active_pub = Camera(
            name="Active Webcam",
            ip_address="0.0.0.0",
            port=554,
            owner_id=owner.id,
            rtsp_url=None,
            source_type=SOURCE_PUBLISHER,
            is_active=True,
            status="unknown",
        )
        inactive = Camera(
            name="Paused",
            ip_address="10.0.0.2",
            port=554,
            owner_id=owner.id,
            rtsp_url="rtsp://10.0.0.2/live",
            is_active=False,
            status="unknown",
        )
        deleted = Camera(
            name="Deleted",
            ip_address="10.0.0.3",
            port=554,
            owner_id=owner.id,
            rtsp_url="rtsp://10.0.0.3/live",
            is_active=False,
            status="unknown",
            deleted_at=datetime.now(UTC),
        )
        db.add_all([active_rtsp, active_pub, inactive, deleted])
        db.commit()
        active_ids = (active_rtsp.id, active_pub.id)

    @contextmanager
    def fake_session():
        s = test_session()
        try:
            yield s
        finally:
            s.close()

    monkeypatch.setattr(settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(settings, "mediamtx_path_mode", "id")
    monkeypatch.setattr(startup, "SessionLocal", fake_session)

    order: list[tuple[str, object]] = []

    async def fake_defaults():
        return {"status": "ok"}

    async def fake_sweep(keep_names, *, confirm_keep_names=None):
        order.append(("sweep", set(keep_names)))
        assert confirm_keep_names is not None
        assert confirm_keep_names() == set(keep_names)
        return {"deleted": ["cam-99"], "failed": []}

    async def fake_prov(db, camera, config, max_retries, retry_delay):
        order.append(("provision", camera.id))
        return {"camera_id": camera.id, "status": "success"}

    monkeypatch.setattr(startup.MediaMtxStartupService, "push_path_defaults", staticmethod(fake_defaults))
    monkeypatch.setattr(MediaMtxAdminService, "delete_orphan_camera_paths", staticmethod(fake_sweep))
    monkeypatch.setattr(startup.MediaMtxStartupService, "_provision_camera_with_retry", staticmethod(fake_prov))
    monkeypatch.setattr("services.camera_identity.protect_camera_dir", lambda *a, **k: None)

    result = asyncio.run(startup.MediaMtxStartupService.auto_provision_all_cameras(delay_seconds=0))
    expected_keep = {
        f"cam-{active_ids[0]}",
        f"cam-{active_ids[0]}-sub",
        f"cam-{active_ids[1]}",
        f"cam-{active_ids[1]}-sub",
    }
    assert order[0] == ("sweep", expected_keep)
    assert [step for step, _ in order[1:]] == ["provision", "provision"]
    assert result["orphans"] == {"deleted": ["cam-99"], "failed": []}


def test_delete_orphan_camera_paths_handles_timeout_empty_list_and_confirm_hook(admin_api):
    import asyncio

    admin_api.setattr(settings, "mediamtx_stream_prefix", "cam-")
    deleted: list[str] = []

    def handler(request):
        if request.method == "GET" and request.url.path.endswith("/config/paths/list"):
            return httpx.Response(
                200,
                json={
                    "pageCount": 0,
                    "items": [
                        {"name": None},
                        {},
                        {"name": "cam-timeout"},
                        {"name": "cam-new"},
                        {"name": "cam-gone"},
                    ],
                },
            )
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "cam-timeout":
            raise httpx.ReadTimeout("timed out")
        deleted.append(name)
        return httpx.Response(200, json={})

    _client_with(admin_api, handler)
    result = asyncio.run(
        MediaMtxAdminService.delete_orphan_camera_paths(
            set(), confirm_keep_names=lambda: {"cam-new"}
        )
    )
    assert result == {"deleted": ["cam-gone"], "failed": ["cam-timeout"]}
    assert deleted == ["cam-gone"]


def test_active_camera_path_names_ip_mode_keeps_shared_ip_for_active_camera(monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.database import Base
    from models import Camera, Role, User
    from services.mediamtx_startup_service import MediaMtxStartupService

    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)
    monkeypatch.setattr(settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(settings, "mediamtx_path_mode", "ip")
    with session_factory() as db:
        role = Role(name="admin", description="test")
        db.add(role)
        db.flush()
        owner = User(
            username="owner",
            email="owner@example.com",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            password_set=True,
            role_id=role.id,
        )
        db.add(owner)
        db.flush()
        db.add_all(
            [
                Camera(
                    name="Live",
                    ip_address="10.0.0.5",
                    port=554,
                    owner_id=owner.id,
                    is_active=True,
                    status="unknown",
                ),
                Camera(
                    name="Deleted duplicate",
                    ip_address="10.0.0.5",
                    port=554,
                    owner_id=owner.id,
                    is_active=False,
                    status="unknown",
                    deleted_at=datetime.now(UTC),
                ),
                Camera(
                    name="Deleted alone",
                    ip_address="10.0.0.6",
                    port=554,
                    owner_id=owner.id,
                    is_active=False,
                    status="unknown",
                    deleted_at=datetime.now(UTC),
                ),
            ]
        )
        db.commit()
        assert MediaMtxStartupService._active_camera_path_names(db) == {
            "cam-10_0_0_5",
            "cam-10_0_0_5-sub",
        }


def test_active_camera_path_names_keeps_null_is_active_camera(monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.database import Base
    from models import Camera, Role, User
    from services.mediamtx_startup_service import MediaMtxStartupService

    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)
    monkeypatch.setattr(settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(settings, "mediamtx_path_mode", "id")
    with session_factory() as db:
        role = Role(name="admin", description="test")
        db.add(role)
        db.flush()
        owner = User(
            username="owner",
            email="owner@example.com",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            password_set=True,
            role_id=role.id,
        )
        db.add(owner)
        db.flush()
        null_cam = Camera(
            name="Legacy NULL active",
            ip_address="10.0.0.9",
            port=554,
            owner_id=owner.id,
            is_active=True,
            status="unknown",
        )
        paused = Camera(
            name="Paused",
            ip_address="10.0.0.10",
            port=554,
            owner_id=owner.id,
            is_active=False,
            status="unknown",
        )
        deleted_null = Camera(
            name="Deleted NULL active",
            ip_address="10.0.0.11",
            port=554,
            owner_id=owner.id,
            is_active=True,
            status="unknown",
            deleted_at=datetime.now(UTC),
        )
        db.add_all([null_cam, paused, deleted_null])
        db.commit()
        db.execute(
            text("UPDATE cameras SET is_active = NULL WHERE id IN (:live_id, :deleted_id)"),
            {"live_id": null_cam.id, "deleted_id": deleted_null.id},
        )
        db.commit()
        assert MediaMtxStartupService._active_camera_path_names(db) == {
            f"cam-{null_cam.id}",
            f"cam-{null_cam.id}-sub",
        }


def test_sweep_deletes_nothing_when_the_live_cameras_cannot_be_read(monkeypatch):
    """An unreadable database must not look like "no cameras": with an empty
    keep-list the sweep would take every camera's path down (#926)."""
    import asyncio

    from services import mediamtx_startup_service as startup

    def broken_session():
        raise RuntimeError("database is starting up")

    swept: list[set[str]] = []

    async def fake_sweep(keep_names, *, confirm_keep_names=None):
        swept.append(set(keep_names))
        return {"deleted": [], "failed": []}

    monkeypatch.setattr(startup, "SessionLocal", broken_session)
    monkeypatch.setattr(
        MediaMtxAdminService, "delete_orphan_camera_paths", staticmethod(fake_sweep)
    )

    result = asyncio.run(startup.MediaMtxStartupService.sweep_orphan_paths())
    assert result == {"deleted": [], "failed": [], "error": "database is starting up"}
    assert swept == []


def test_sweep_reports_a_mediamtx_that_does_not_answer(monkeypatch):
    """Core's boot loop calls the sweep before MediaMTX is known to be up;
    the failure is returned, not raised, so provisioning still runs."""
    import asyncio
    from contextlib import contextmanager

    from services import mediamtx_startup_service as startup

    @contextmanager
    def fake_session():
        yield object()

    async def unreachable(keep_names, *, confirm_keep_names=None):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(startup, "SessionLocal", fake_session)
    monkeypatch.setattr(
        startup.MediaMtxStartupService,
        "_active_camera_path_names",
        staticmethod(lambda db: {"cam-1", "cam-1-sub"}),
    )
    monkeypatch.setattr(
        MediaMtxAdminService, "delete_orphan_camera_paths", staticmethod(unreachable)
    )

    result = asyncio.run(startup.MediaMtxStartupService.sweep_orphan_paths())
    assert result == {"deleted": [], "failed": [], "error": "connection refused"}


def test_cores_boot_loop_sweeps_orphans_before_it_provisions():
    """MediaMTX outlives a core restart, so an orphan left by a failed delete
    is only found by core's own boot loop, and it has to go before a
    replacement webcam's path is added (#926). The loop is a closure inside
    the lifespan, so this reads the source."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    boot = source[source.index("async def background_mediamtx_provisioning"):]
    sweep = boot.index("await _MtxStartup.sweep_orphan_paths()")
    assert sweep < boot.index("_MtxAdmin.upsert_path(")
