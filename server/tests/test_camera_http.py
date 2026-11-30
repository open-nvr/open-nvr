# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Camera HTTP and RTSP through a camera's provider (services/camera_http.py).

A provider camera is reached by a route name that only camera_http_client()
understands; the provider is told which camera, never an address of core's
choosing, and only a provider core registered itself is ever called."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from services import camera_http as ch


def _cam(**kw):
    base = {"id": 7, "ip_address": "0.0.0.0", "source_type": "publisher", "source_device": None,
            "managed_by": "sites", "control_via_provider": True, "publisher_substream": None, "deleted_at": None}
    return SimpleNamespace(**{**base, **kw})


@pytest.fixture(autouse=True)
def _providers():
    ch._providers.clear()
    ch.set_resolver(None)
    yield
    ch._providers.clear()
    ch.set_resolver(None)


# ── names ────────────────────────────────────────────────────────────────


def test_a_carried_camera_gets_a_route_name_and_an_ip_camera_keeps_its_address():
    assert ch.control_host(_cam()) == "c7.sites.opennvr-provider.invalid"
    assert ch.control_host(_cam(source_type="rtsp", ip_address="192.168.1.64", managed_by=None)) == "192.168.1.64"
    # Owned but not carried (no control route): never a route.
    assert ch.control_host(_cam(control_via_provider=None)) == "0.0.0.0"
    # A provider id that is not a plain name never becomes part of a host.
    assert ch.control_host(_cam(managed_by="evil.example.com")) == "0.0.0.0"


def test_routes_are_parsed_and_nothing_else_is():
    assert ch.parse_route("c7.sites.opennvr-provider.invalid") == ch.Route("sites", camera_id=7)
    assert ch.parse_route(ch.device_host("sites", "192.168.1.64", "s6")) == ch.Route(
        "sites", device="192.168.1.64", context="s6")
    assert ch.Route("sites", device="192.168.1.64", context="s6").target() == {"device": "192.168.1.64", "context": "s6"}
    for bad in ("192.168.1.64", "c7.sites.opennvr-provider.invalid.example.com",
                "d300-1-1-1.s6.sites.opennvr-provider.invalid", "c7..opennvr-provider.invalid",
                "d192-168-1-64.sites.opennvr-provider.invalid"):
        assert ch.parse_route(bad) is None, bad


def test_only_plain_provider_ids_can_be_registered():
    with pytest.raises(ValueError):
        ch.register_provider("evil.example.com", "http://x")
    with pytest.raises(ValueError):
        ch.device_host("sites", "192.168.1.64", "evil.example")


# ── the transport ────────────────────────────────────────────────────────


def _mock_provider(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(ch.httpx, "AsyncClient", factory)


def test_a_request_for_a_route_goes_to_its_provider_with_its_key(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-opennvr-call")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": 200, "headers": {"Content-Type": ["text/xml"]},
                                         "body_b64": base64.b64encode(b"<ok/>").decode()})

    ch.register_provider("sites", "http://opennvr-sites:9400/", lambda: {"X-OpenNVR-Call": "tok-1"})
    monkeypatch.setattr(ch, "_camera_belongs", lambda route: True)
    _mock_provider(monkeypatch, handler)

    async def go():
        transport = ch.ProviderAwareTransport()
        req = httpx.Request("POST", "http://c7.sites.opennvr-provider.invalid:8080/onvif/device_service?x=1",
                            content=b"<soap/>", headers={"Authorization": "Digest abc"})
        return await transport.handle_async_request(req)

    res = asyncio.run(go())
    assert res.status_code == 200 and res.content == b"<ok/>"
    assert seen["url"] == "http://opennvr-sites:9400/_core/relay/http"
    assert seen["key"] == "tok-1"
    body = seen["body"]
    # The camera by id; no address of core's choosing.
    assert body["camera_id"] == 7 and "url" not in body and "host" not in body
    assert body["port"] == 8080 and body["path"] == "/onvif/device_service?x=1" and body["method"] == "POST"
    assert base64.b64decode(body["body_b64"]) == b"<soap/>"
    assert body["headers"]["authorization"] == ["Digest abc"]


def test_a_route_without_a_registered_provider_or_owner_goes_nowhere(monkeypatch):
    def handler(request):  # pragma: no cover - must not be called
        raise AssertionError("no provider may be called")

    _mock_provider(monkeypatch, handler)

    async def go(host):
        transport = ch.ProviderAwareTransport()
        return await transport.handle_async_request(httpx.Request("GET", f"http://{host}/x"))

    # No provider registered for this id.
    with pytest.raises(httpx.ConnectError):
        asyncio.run(go("c7.sites.opennvr-provider.invalid"))
    # Registered, but the camera is not (or no longer) its own.
    ch.register_provider("sites", "http://opennvr-sites:9400")
    monkeypatch.setattr(ch, "_camera_belongs", lambda route: False)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(go("c7.sites.opennvr-provider.invalid"))


def test_a_provider_error_is_a_connect_error(monkeypatch):
    ch.register_provider("sites", "http://opennvr-sites:9400")
    monkeypatch.setattr(ch, "_camera_belongs", lambda route: True)
    _mock_provider(monkeypatch, lambda r: httpx.Response(200, json={"error": "camera unreachable"}))

    async def go():
        return await ch.ProviderAwareTransport().handle_async_request(
            httpx.Request("GET", "http://c7.sites.opennvr-provider.invalid/x"))

    with pytest.raises(httpx.ConnectError, match="camera unreachable"):
        asyncio.run(go())


# ── ownership, on a real database ────────────────────────────────────────


def test_a_camera_route_needs_the_camera_to_be_that_providers(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import core.database as dbmod
    from models import Base, Camera

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[Camera.__table__])
    session_factory = sessionmaker(bind=engine)
    with session_factory() as s:
        for cid, owner, carried in ((7, "sites", True), (8, "other", True), (9, "sites", None)):
            s.add(Camera(id=cid, name=f"c{cid}", ip_address="0.0.0.0", owner_id=1, source_type="publisher",
                         managed_by=owner, control_via_provider=carried))
        s.commit()
    monkeypatch.setattr(dbmod, "SessionLocal", session_factory)
    assert ch._camera_belongs(ch.Route("sites", camera_id=7))
    assert not ch._camera_belongs(ch.Route("sites", camera_id=8))  # another provider's
    assert not ch._camera_belongs(ch.Route("sites", camera_id=9))  # not carried
    assert not ch._camera_belongs(ch.Route("sites", camera_id=99))  # gone


# ── ONVIF and RTSP through a route ───────────────────────────────────────


def test_xaddrs_of_a_carried_camera_stay_on_its_route():
    from services.onvif_digest_service import route_xaddr

    route = "c7.sites.opennvr-provider.invalid"
    assert route_xaddr("http://192.168.1.64:8080/onvif/media", route) == f"http://{route}:8080/onvif/media"
    assert route_xaddr("http://192.168.1.64/onvif/media", "192.168.1.64") == "http://192.168.1.64/onvif/media"


def test_an_rtsp_describe_for_a_route_goes_through_the_provider(monkeypatch):
    from services import camera_source_resolver as csr

    sent = {}

    async def fake_exchange(host, port, request, timeout=6.0):
        sent.update(host=host, port=port, request=request)
        return (b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n"
                b"WWW-Authenticate: Basic realm=\"cam\"\r\n"
                b"WWW-Authenticate: Digest realm=\"cam\", nonce=\"n1\"\r\n\r\n")

    monkeypatch.setattr(ch, "rtsp_exchange", fake_exchange)
    route = "c7.sites.opennvr-provider.invalid"
    code, headers = asyncio.run(csr._describe(route, 554, f"rtsp://{route}:554/live", None, 3.0))
    assert code == 401 and sent["port"] == 554 and sent["request"].startswith(b"DESCRIBE rtsp://")
    # Both challenges kept, Digest first.
    assert headers["www-authenticate"].startswith("Digest")
    assert headers["www-authenticate-all"].split("\n")[1].startswith("Basic")
