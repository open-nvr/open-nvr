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
