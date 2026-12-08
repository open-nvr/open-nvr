# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""GET /recordings/tracks/{camera_id}: the playback boxes endpoint.

Pinned: it is the camera's view permission that decides (as for the
footage itself), the window is bounded, and the DB connection is handed
back before the file read.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
sys.modules.pop("core.logging_config", None)

from fastapi import HTTPException  # noqa: E402

import core.database as database  # noqa: E402
from models import Camera  # noqa: E402
from routers import recordings  # noqa: E402
from services import track_history  # noqa: E402


class _User:
    def __init__(self, uid, superuser=False):
        self.id, self.is_superuser, self.is_active = uid, superuser, True


class _Cam:
    def __init__(self, cid, owner_id):
        self.id, self.owner_id, self.ip_address = cid, owner_id, "10.0.0.1"


class _Query:
    def __init__(self, entity, cams):
        self.entity, self.cams = entity, cams

    def filter(self, *a, **k):
        return self

    def first(self):
        return self.cams[0] if self.entity is Camera and self.cams else None


class _Db:
    def __init__(self, cams):
        self.cams = cams

    def query(self, *entities):
        return _Query(entities[0], self.cams)


@pytest.fixture
def wired(monkeypatch):
    state = {"user": _User(1, superuser=True), "released": 0, "read": None}

    async def _auth(request, db):
        return state["user"]

    def _release(db):
        state["released"] += 1

    def _read(cam, start_ms, end_ms):
        assert state["released"], "the DB connection must be back before the file read"
        state["read"] = (cam, start_ms, end_ms)
        return [{"t": start_ms + 5, "source": "tier0", "calibrating": False, "tracks": []}]

    monkeypatch.setattr(recordings, "_authenticate_request", _auth)
    monkeypatch.setattr(database, "release", _release)
    monkeypatch.setattr(track_history, "read_frames", _read)
    return state


def _call(db, start="2026-12-03T10:00:00Z", end="2026-12-03T10:01:00Z", cam=9):
    return asyncio.run(recordings.get_recorded_tracks(camera_id=cam, start=start, end=end,
                                                      request=None, db=db))


def test_a_viewer_of_the_camera_gets_its_frames(wired):
    out = _call(_Db([_Cam(9, owner_id=2)]))
    assert wired["read"][0] == 9
    assert wired["read"][2] - wired["read"][1] == 60_000
    assert out["frames"][0]["source"] == "tier0" and out["truncated"] is False


def test_someone_who_may_not_see_the_camera_gets_403(wired):
    wired["user"] = _User(5)
    db = _Db([_Cam(9, owner_id=2)])
    with pytest.raises(HTTPException) as e:
        _call(db)
    assert e.value.status_code == 403
    assert wired["read"] is None


def test_an_unknown_camera_is_404(wired):
    with pytest.raises(HTTPException) as e:
        _call(_Db([]))
    assert e.value.status_code == 404


def test_unauthenticated_is_401(wired):
    wired["user"] = None
    with pytest.raises(HTTPException) as e:
        _call(_Db([_Cam(9, owner_id=2)]))
    assert e.value.status_code == 401


@pytest.mark.parametrize("start,end", [
    ("2026-12-03T10:00:00Z", "2026-12-03T10:16:00Z"),   # longer than 15 minutes
    ("2026-12-03T10:01:00Z", "2026-12-03T10:00:00Z"),   # backwards
    ("yesterday", "2026-12-03T10:00:00Z"),
])
def test_bad_windows_are_400(wired, start, end):
    with pytest.raises(HTTPException) as e:
        _call(_Db([_Cam(9, owner_id=2)]), start=start, end=end)
    assert e.value.status_code == 400
    assert wired["read"] is None
