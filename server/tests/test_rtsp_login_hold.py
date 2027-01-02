# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A camera whose RTSP login is refused is not handed to MediaMTX to retry.

MediaMTX retries a failed source every ~5 s forever, so a wrong password in
a stream URL locked a Hikvision NVR's account and kept it locked (Discord
report, 2026-11-27). These tests run the probe against a small real RTSP
server on localhost, then check the gate in provision_path, the offline
detection and the 10-minute retry.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import sys
import types as _types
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

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from services import camera_auth_guard as guard  # noqa: E402
from services import rtsp_login_hold as hold  # noqa: E402

REALM, NONCE = "IP Camera(C1234)", "4d2f6e0a1b"


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


class FakeCamera:
    """RTSP server that wants Digest for ``user``/``password`` (or no login)."""

    def __init__(self, user="admin", password="right", *, auth=True, reply=None,
                 serves=None):
        self.user, self.password, self.auth, self.reply = user, password, auth, reply
        #: Paths this camera serves; None for all. A login at any other path
        #: is answered 401 even when it is right (#1458).
        self.serves = serves
        self.connections = 0
        self.logins = 0
        self.server = None
        self.port = 0

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    def url(self, user="admin", password="right", scheme="rtsp",
            path="/Streaming/Channels/101"):
        return f"{scheme}://{user}:{password}@127.0.0.1:{self.port}{path}"

    async def _serve(self, reader, writer):
        self.connections += 1
        try:
            while True:
                head = []
                while True:
                    line = await reader.readline()
                    if not line:
                        return
                    if line in (b"\r\n", b"\n"):
                        break
                    head.append(line.decode())
                if self.reply is not None:
                    writer.write(self.reply)
                    await writer.drain()
                    return
                method, uri, _ = head[0].split(" ", 2)
                auth = next((h.split(":", 1)[1].strip() for h in head
                             if h.lower().startswith("authorization:")), None)
                if not self.auth:
                    code = 200
                elif auth is None:
                    code = 401
                else:
                    self.logins += 1
                    got = re.search(r'response="([^"]+)"', auth).group(1)
                    ha1 = _md5(f"{self.user}:{REALM}:{self.password}")
                    want = _md5(f"{ha1}:{NONCE}:{_md5(f'{method}:{uri}')}")
                    user_ok = f'username="{self.user}"' in auth
                    code = 200 if (got == want and user_ok) else 401
                    path = "/" + uri.split("/", 3)[3] if uri.count("/") >= 3 else "/"
                    if self.serves is not None and path not in self.serves:
                        code = 401
                body = "Unauthorized" if code == 401 else "v=0\r\n"
                hdrs = [f"RTSP/1.0 {code} {'OK' if code == 200 else 'Unauthorized'}",
                        "CSeq: 1", f"Content-Length: {len(body)}"]
                if code == 401:
                    hdrs.append('WWW-Authenticate: Basic realm="x"')
                    hdrs.append(f'WWW-Authenticate: Digest realm="{REALM}", nonce="{NONCE}"')
                writer.write(("\r\n".join(hdrs) + "\r\n\r\n" + body).encode())
                await writer.drain()
        finally:
            writer.close()


# --- the probe ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrong_password_is_refused_and_right_one_accepted():
    async with FakeCamera() as cam:
        assert await hold.probe_login(cam.url(password="wrong")) == hold.REFUSED
        assert await hold.probe_login(cam.url()) == hold.ACCEPTED
        # Each probe answered its challenge on its own single connection.
        assert cam.connections == 2


@pytest.mark.asyncio
async def test_special_characters_in_the_url_are_decoded():
    async with FakeCamera(password="p@ss:w/rd#1") as cam:
        assert await hold.probe_login(cam.url(password="p%40ss%3Aw%2Frd%231")) == hold.ACCEPTED


@pytest.mark.asyncio
async def test_anything_unreadable_is_unknown_never_refused():
    async with FakeCamera(auth=False) as open_cam:
        assert await hold.probe_login(open_cam.url()) == hold.ACCEPTED
    async with FakeCamera(reply=b"HTTP/1.1 400 Bad Request\r\n\r\n") as web:
        assert await hold.probe_login(web.url()) == hold.UNKNOWN
    async with FakeCamera() as cam:
        assert await hold.probe_login(cam.url(scheme="rtsps")) == hold.UNKNOWN
        assert await hold.probe_login(f"rtsp://127.0.0.1:{cam.port}/x") == hold.UNKNOWN
        port = cam.port
    assert await hold.probe_login(f"rtsp://a:b@127.0.0.1:{port}/x", timeout=0.5) == hold.UNKNOWN


# --- the gate in provisioning ------------------------------------------------


@pytest.mark.asyncio
async def test_gate_withholds_a_refused_login_and_does_not_ask_again():
    async with FakeCamera() as cam:
        refused = await hold.gate(7, "cam-7", {"source_url": cam.url(password="wrong")})
        again = await hold.gate(7, "cam-7", {"source_url": cam.url(password="wrong")})

        assert refused["status"] == "error"
        assert refused["action"] == "rtsp_login_refused"
        assert "refused the RTSP username or password" in refused["details"]["error"]
        assert again["action"] == "rtsp_login_refused"
        assert cam.logins == 1
        assert hold.is_held(7)
        assert hold.held_reason(7) == "login"

        # A corrected password is tried at once and releases the camera.
        assert await hold.gate(7, "cam-7", {"source_url": cam.url()}) is None
        assert not hold.is_held(7)
        assert hold.held_reason(7) is None
        # An accepted login is not probed again on the next provision.
        assert await hold.gate(7, "cam-7", {"source_url": cam.url()}) is None
        assert cam.logins == 2


# --- a refusal belongs to the address it came from (#1458) --------------------

MAIN, SUB, BARE = "/Preview_01_main", "/h264Preview_01_sub", "/"


@pytest.mark.asyncio
async def test_a_corrected_address_is_tried_during_the_hold():
    """The report: the stored main address had no stream name, the camera
    answered it 401, and the corrected address was refused unseen because the
    hold was on the login."""
    async with FakeCamera(serves={MAIN}) as cam:
        refused = await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)})
        assert refused["action"] == "rtsp_login_refused"
        assert "or stream address is saved" in refused["details"]["error"]

        assert await hold.gate(7, "cam-7", {"source_url": cam.url(path=MAIN)}) is None
        assert not hold.is_held(7)
        assert cam.logins == 2

        # The login is now known to work: the old address is an address
        # problem, and it is still not asked again during its hold.
        again = await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)})
        assert again["action"] == "rtsp_address_refused"
        assert cam.logins == 2


@pytest.mark.asyncio
async def test_the_other_stream_tells_a_wrong_address_from_a_wrong_password():
    async with FakeCamera(serves={MAIN, SUB}) as cam:
        cfg = {"source_url": cam.url(path=BARE), "substream_url": cam.url(path=SUB)}
        held = await hold.gate(7, "cam-7", cfg)
        again = await hold.gate(7, "cam-7", cfg)

        assert held["action"] == again["action"] == "rtsp_address_refused"
        # The camera list shows this reason (CameraResponse.stream_hold).
        assert hold.held_reason(7) == "address"
        assert "address (RTSP URL) is probably wrong" in held["details"]["error"]
        assert "refused the RTSP username or password" not in held["details"]["error"]
        assert hold.is_held(7)
        # One login at the bad address, one at the substream, none after.
        assert cam.logins == 2

        fixed = {"source_url": cam.url(path=MAIN), "substream_url": cam.url(path=SUB)}
        assert await hold.gate(7, "cam-7", fixed) is None
        assert not hold.is_held(7)


@pytest.mark.asyncio
async def test_a_wrong_password_costs_one_extra_login_once(monkeypatch):
    """Asking the substream must not turn one wrong login per hold into two."""
    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hold.time, "monotonic", lambda: now[0])
    async with FakeCamera(serves={MAIN, SUB}) as cam:
        cfg = {"source_url": cam.url(password="wrong", path=MAIN),
               "substream_url": cam.url(password="wrong", path=SUB)}
        first = await hold.gate(7, "cam-7", cfg)
        assert first["action"] == "rtsp_login_refused"
        assert cam.logins == 2

        for _round in range(3):
            now[0] += hold.HOLD_S + 1
            again = await hold.gate(7, "cam-7", cfg)
            assert again["action"] == "rtsp_login_refused"
        assert cam.logins == 2 + 3


@pytest.mark.asyncio
async def test_a_recorders_channels_do_not_each_send_the_wrong_password(monkeypatch):
    """Sixteen channels of one recorder share a login and each has its own
    address. Trying every address that was not refused before would send the
    wrong password once per channel (and once per substream) and lock the
    account, which is the thing the hold exists to prevent."""
    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hold.time, "monotonic", lambda: now[0])

    def cfg(cam, ch):
        return {"source_url": cam.url(password="wrong", path=f"/Streaming/Channels/{ch}01"),
                "substream_url": cam.url(password="wrong", path=f"/Streaming/Channels/{ch}02")}

    async with FakeCamera() as cam:
        for ch in range(1, 17):
            held = await hold.gate(ch, f"cam-{ch}", cfg(cam, ch))
            assert held["action"] == "rtsp_login_refused"
            assert hold.held_reason(ch) == "login"
        # The first channel and its substream, and nothing for the other 15.
        assert cam.logins == 2

        # Each later round is one wrong login for the whole recorder, and it
        # does not matter which channel comes first.
        for _round in range(3):
            now[0] += hold.HOLD_S + 1
            for ch in range(16, 0, -1):
                again = await hold.gate(ch, f"cam-{ch}", cfg(cam, ch))
                assert again["action"] == "rtsp_login_refused"
        assert cam.logins == 2 + 3


@pytest.mark.asyncio
async def test_a_camera_that_waited_unasked_is_released_when_the_login_is_accepted():
    """Camera 8 shares the login with camera 7 and its address is fine. It
    waits while the login is held, and it is not called a wrong address once
    camera 7's corrected address shows that the login works."""
    async with FakeCamera(serves={MAIN, SUB}) as cam:
        assert (await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)}))["action"] == "rtsp_login_refused"
        waiting = await hold.gate(8, "cam-8", {"source_url": cam.url(path=SUB)})
        assert waiting["action"] == "rtsp_login_refused"
        assert cam.logins == 1

        assert await hold.gate(7, "cam-7", {"source_url": cam.url(path=MAIN)}) is None
        assert await hold.gate(8, "cam-8", {"source_url": cam.url(path=SUB)}) is None
        assert not hold.is_held(8)
        assert cam.logins == 3


@pytest.mark.asyncio
async def test_a_held_camera_reads_address_once_the_login_is_accepted_elsewhere(monkeypatch):
    """Camera 7 is held for a refused login. When camera 8's corrected address
    shows that the login works, camera 7's reason is its address, and the
    camera list must say so at once, not at camera 7's next retry."""
    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hold.time, "monotonic", lambda: now[0])
    async with FakeCamera(serves={MAIN}) as cam:
        await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)})
        await hold.gate(8, "cam-8", {"source_url": cam.url(path="/x")})
        now[0] += hold.HOLD_S + 1
        # Camera 8 is the one asked in the next round, and is refused too.
        await hold.gate(8, "cam-8", {"source_url": cam.url(path="/x")})
        await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)})
        assert hold.held_reason(7) == hold.held_reason(8) == "login"
        assert cam.logins == 2

        assert await hold.gate(8, "cam-8", {"source_url": cam.url(path=MAIN)}) is None
        assert hold.held_reason(8) is None
        assert hold.held_reason(7) == "address"
        again = await hold.gate(7, "cam-7", {"source_url": cam.url(path=BARE)})
        assert again["action"] == "rtsp_address_refused"
        assert cam.logins == 3


@pytest.mark.asyncio
async def test_another_cameras_login_does_not_vouch():
    """A substream with another login says nothing about this login. (Both
    fakes are 127.0.0.1, and a hold is per device, so the login is what
    tells them apart here.)"""
    async with FakeCamera(serves={MAIN}) as cam, FakeCamera(user="viewer") as other:
        cfg = {"source_url": cam.url(path=BARE),
               "substream_url": other.url(user="viewer")}
        held = await hold.gate(7, "cam-7", cfg)
        assert held["action"] == "rtsp_login_refused"
        assert other.logins == 0


@pytest.mark.asyncio
async def test_offline_camera_at_a_wrong_address_is_held_as_an_address(monkeypatch):
    import core.database as cdb
    from services.mediamtx_admin_service import MediaMtxAdminService as M

    removed = []

    async def _unprovision(camera_id, ip):
        removed.append(camera_id)
        return {"status": "ok"}

    monkeypatch.setattr(M, "unprovision_path", staticmethod(_unprovision))
    async with FakeCamera(serves={MAIN, SUB}) as cam:
        camera = _camera(cam.url(path=BARE))
        camera.substream_url = cam.url(path=SUB)
        monkeypatch.setattr(cdb, "SessionLocal", lambda: _Db(camera))

        assert await hold.check_offline_camera(5) == hold.WRONG_ADDRESS
        assert await hold.check_offline_camera(5) == hold.WRONG_ADDRESS

    assert removed == [5]
    assert hold.is_held(5)
    assert cam.logins == 2


@pytest.mark.asyncio
async def test_a_wrong_address_is_provisioned_again_once_its_hold_runs_out(monkeypatch):
    import core.database as cdb
    from services.mediamtx_startup_service import MediaMtxStartupService as S

    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hold.time, "monotonic", lambda: now[0])
    provisioned = []

    async def _provision(camera_id, force=False):
        provisioned.append(camera_id)
        return {"status": "success"}

    monkeypatch.setattr(S, "provision_camera_by_id", staticmethod(_provision))
    async with FakeCamera(serves={MAIN, SUB}) as cam:
        url = cam.url(path=BARE)
        monkeypatch.setattr(cdb, "SessionLocal", lambda: _Db(_camera(url, cid=4)))
        held = await hold.gate(4, "cam-4", {"source_url": url, "substream_url": cam.url(path=SUB)})
        assert held["action"] == "rtsp_address_refused"

        hold.retry_due()
        await asyncio.sleep(0)
        assert provisioned == []

        now[0] += hold.HOLD_S + 1
        hold.retry_due()
        await asyncio.sleep(0)
        assert provisioned == [4]


@pytest.mark.asyncio
async def test_gate_ignores_publishers_and_urls_without_a_login():
    assert await hold.gate(1, "cam-1", {"source_type": "publisher"}) is None
    assert await hold.gate(1, "cam-1", {"source_url": "rtsp://10.0.0.1/x"}) is None


@pytest.mark.asyncio
async def test_provision_path_never_hands_a_refused_login_to_mediamtx(monkeypatch):
    from services.mediamtx_admin_service import MediaMtxAdminService as M

    monkeypatch.setattr(M, "is_configured", staticmethod(lambda: True))

    class _NoHttp:
        def __init__(self, *a, **k):
            raise AssertionError("MediaMTX must not be called")

    import services.mediamtx_admin_service as mas

    monkeypatch.setattr(mas.httpx, "AsyncClient", _NoHttp)
    async with FakeCamera() as cam:
        cfg = {"source_url": cam.url(password="wrong"), "rtsp_transport": "tcp"}
        added = await M.provision_path(9, "127.0.0.1", cfg)
        replaced = await M.replace_path(9, "127.0.0.1", cfg)

    assert added["action"] == replaced["action"] == "rtsp_login_refused"
    assert cam.logins == 1


# --- detection and retry -----------------------------------------------------


class _Db:
    def __init__(self, camera):
        self.camera = camera

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def query(self, _model):
        return self

    def filter(self, *_a):
        return self

    def first(self):
        return self.camera


def _camera(url, cid=5):
    return _types.SimpleNamespace(
        id=cid, is_active=True, rtsp_url=url, ip_address="127.0.0.1",
        source_type="rtsp", site_id=None, site_lan_host=None,
    )


@pytest.mark.asyncio
async def test_offline_camera_with_a_refused_login_loses_its_paths(monkeypatch):
    import core.database as cdb
    from services.mediamtx_admin_service import MediaMtxAdminService as M

    removed = []

    async def _unprovision(camera_id, ip):
        removed.append(camera_id)
        return {"status": "ok"}

    monkeypatch.setattr(M, "unprovision_path", staticmethod(_unprovision))
    async with FakeCamera() as cam:
        monkeypatch.setattr(cdb, "SessionLocal", lambda: _Db(_camera(cam.url(password="wrong"))))

        assert await hold.check_offline_camera(5) == hold.REFUSED
        assert await hold.check_offline_camera(5) == hold.REFUSED

    assert removed == [5]
    assert hold.is_held(5)
    assert cam.logins == 1


@pytest.mark.asyncio
async def test_offline_camera_with_a_good_login_is_left_alone(monkeypatch):
    import core.database as cdb
    from services.mediamtx_admin_service import MediaMtxAdminService as M

    async def _unprovision(camera_id, ip):
        raise AssertionError("a camera with a working login keeps its paths")

    monkeypatch.setattr(M, "unprovision_path", staticmethod(_unprovision))
    async with FakeCamera() as cam:
        monkeypatch.setattr(cdb, "SessionLocal", lambda: _Db(_camera(cam.url())))
        assert await hold.check_offline_camera(5) == hold.ACCEPTED
    assert not hold.is_held(5)


@pytest.mark.asyncio
async def test_offline_checks_are_rate_limited(monkeypatch):
    calls = []

    async def _check(camera_id):
        calls.append(camera_id)

    monkeypatch.setattr(hold, "check_offline_camera", _check)
    hold.schedule_offline_check(3)
    hold.schedule_offline_check(3)
    await asyncio.sleep(0)
    assert calls == [3]


@pytest.mark.asyncio
async def test_held_camera_is_provisioned_again_once_the_hold_runs_out(monkeypatch):
    import core.database as cdb
    from services.mediamtx_startup_service import MediaMtxStartupService as S

    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hold.time, "monotonic", lambda: now[0])
    provisioned = []

    async def _provision(camera_id, force=False):
        provisioned.append(camera_id)
        return {"status": "success"}

    monkeypatch.setattr(S, "provision_camera_by_id", staticmethod(_provision))
    async with FakeCamera() as cam:
        url = cam.url(password="wrong")
        monkeypatch.setattr(cdb, "SessionLocal", lambda: _Db(_camera(url, cid=4)))
        await hold.gate(4, "cam-4", {"source_url": url})

        hold.retry_due()
        await asyncio.sleep(0)
        assert provisioned == []

        now[0] += hold.HOLD_S + 1
        hold.retry_due()
        await asyncio.sleep(0)
        assert provisioned == [4]
        assert not hold.is_held(4)
