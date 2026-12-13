# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The site key works on the Docker network and nowhere else.

nginx marks every request it forwards (X-OpenNVR-Edge) and refuses the
internal routes outright; core treats the site key on a marked request as
no key. App keys and user credentials are unaffected."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from core import site_key
from core.config import settings

KEY = "site-key-for-the-edge-tests-0123456789"
CONF = Path(__file__).resolve().parents[2] / "nginx" / "opennvr.conf"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(settings, "internal_api_key", KEY, raising=False)
    monkeypatch.setattr(site_key, "expected", lambda: KEY)


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "path": "/x", "headers": raw,
                    "query_string": b""})


def test_the_site_key_matches_only_off_the_edge():
    assert site_key.is_site_key(KEY, _request({}))
    assert site_key.is_site_key(KEY, None)
    assert not site_key.is_site_key(KEY, _request({site_key.EDGE_HEADER: "1"}))
    assert not site_key.is_site_key("wrong", _request({}))
    assert not site_key.is_site_key("", _request({}))
    assert not site_key.is_site_key(None, _request({}))


def test_an_unset_site_key_matches_nothing(monkeypatch):
    monkeypatch.setattr(site_key, "expected", lambda: "")
    assert not site_key.is_site_key("", _request({}))
    assert not site_key.is_site_key("anything", _request({}))


def _client(dep):
    app = FastAPI()

    @app.get("/probe")
    def probe(principal=Depends(dep)):
        return {"principal": None if principal is None else type(principal).__name__}

    return TestClient(app)


def test_internal_routes_refuse_the_site_key_through_the_edge(monkeypatch):
    from core.database import get_db
    from routers.internal_camera_agent import _require_internal_key

    client = _client(_require_internal_key)
    client.app.dependency_overrides[get_db] = lambda: None
    assert client.get("/probe", headers={"X-Internal-Api-Key": KEY}).status_code == 200
    r = client.get("/probe", headers={"X-Internal-Api-Key": KEY, site_key.EDGE_HEADER: "1"})
    assert r.status_code == 401


def test_app_registry_reads_refuse_the_site_key_through_the_edge():
    from core.database import get_db
    from routers.apps import get_read_principal

    client = _client(get_read_principal)
    client.app.dependency_overrides[get_db] = lambda: None
    r = client.get("/probe", headers={"X-Internal-Api-Key": KEY})
    assert r.status_code == 200 and r.json() == {"principal": None}
    r = client.get("/probe", headers={"X-Internal-Api-Key": KEY, site_key.EDGE_HEADER: "1"})
    assert r.status_code == 401


def test_the_device_firewall_does_not_wave_the_site_key_through_the_edge():
    from middleware.device_firewall import _has_internal_key

    assert _has_internal_key(_request({"X-Internal-Api-Key": KEY}))
    assert not _has_internal_key(_request({"X-Internal-Api-Key": KEY, site_key.EDGE_HEADER: "1"}))


def _locations(conf: str) -> list[tuple[str, str]]:
    """(location line, body) for every location block in the HTTPS server."""
    https = conf[conf.index("listen 443"):]
    out = []
    for m in re.finditer(r"location\s+([^{]+)\{", https):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(https[i], 0)
            i += 1
        out.append((m.group(1).strip(), https[m.end():i - 1]))
    return out


def test_nginx_refuses_the_internal_routes_and_marks_what_it_forwards_to_core():
    conf = CONF.read_text(encoding="utf-8")
    blocks = _locations(conf)
    internal = [body for where, body in blocks if where == "^~ /api/v1/internal/"]
    assert internal and "return 404" in internal[0]
    to_core = [(where, body) for where, body in blocks if "$core_upstream" in body
               or "opennvr-core" in body]
    assert to_core, "no location proxies to core"
    for where, body in to_core:
        assert re.search(r"proxy_set_header\s+X-OpenNVR-Edge\s+1;", body), where


def test_key_introspection_takes_the_site_key_only_off_the_edge():
    """KAI-C asks whose app key this is with the site key, on the Docker
    network; the same question through the edge is refused."""
    from routers.apps import _require_site_key

    tc = _client(_require_site_key)
    assert tc.get("/probe", headers={"X-Internal-Api-Key": KEY}).status_code == 200
    assert tc.get("/probe", headers={"X-Internal-Api-Key": KEY,
                                     site_key.EDGE_HEADER: "1"}).status_code == 401
    assert tc.get("/probe", headers={"X-Internal-Api-Key": "wrong"}).status_code == 401
    assert tc.get("/probe").status_code == 401
