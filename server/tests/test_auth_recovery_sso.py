# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ways in besides a password, and the way out of a lost one:

* token versions — a reset ends the sessions issued before it;
* the e-mailed reset — same answer for every address, single-use link,
  nothing sent without a mail server;
* OpenID Connect — PKCE start, verified id_token, account resolved by
  subject / e-mail / created with a mapped role, one-time hand-off code,
  password login refused when the site is SSO-only (superusers excepted).

The provider is a fake: discovery, JWKS and token endpoints answered in
process, the id_token signed with a throwaway RSA key.

Run with:
    cd server && pytest tests/test_auth_recovery_sso.py -v
"""
from __future__ import annotations

import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_recovery_sso_test.db")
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

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import jwk, jwt  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as core_auth  # noqa: E402
from core.auth import create_access_token, get_password_hash  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import Permission, Role, User  # noqa: E402
from routers import (
    auth as auth_router,  # noqa: E402
    auth_settings as settings_router,  # noqa: E402
    sso as sso_router,  # noqa: E402
    users as users_router,  # noqa: E402
)
from services import mailer, oidc  # noqa: E402

PASSWORD = "Str0ng!passw0rd"
ISSUER = "https://idp.example.test/dex"
CLIENT_ID = "opennvr"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(auth_router, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(core_auth, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(users_router, "main_logger", _L(), raising=False)
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)
    app = FastAPI()
    for r in (auth_router, sso_router, settings_router, users_router):
        app.include_router(r.router, prefix="/api/v1")

    def _get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db
    db = session_factory()
    # Like the built-in admin role, it gives full access: its holders are
    # administrators (single-superuser plan, S4).
    admin_role = Role(name="admin", description="admins")
    admin_role.permissions.append(Permission(name="full_access", description="all"))
    viewer_role = Role(name="viewer", description="viewers")
    db.add_all([admin_role, viewer_role])
    db.flush()
    secret = pyotp.random_base32()
    root = User(username="root", email="root@example.com", hashed_password=get_password_hash(PASSWORD),
                is_active=True, is_superuser=True, password_set=True, mfa_enabled=True, role_id=admin_role.id)
    root.mfa_secret = secret
    plain = User(username="plain", email="plain@example.com", hashed_password=get_password_hash(PASSWORD),
                 is_active=True, is_superuser=False, password_set=True, mfa_enabled=True, role_id=viewer_role.id)
    plain.mfa_secret = secret
    db.add_all([root, plain])
    db.commit()
    client = TestClient(app, base_url="https://nvr.example.test")
    oidc._discovery_cache.clear()
    oidc._jwks_cache.clear()
    oidc._exchange.clear()
    sso_router._forgot_calls.clear()
    try:
        yield _types.SimpleNamespace(client=client, db=db, root=root, plain=plain, secret=secret,
                                     admin_role=admin_role, viewer_role=viewer_role)
    finally:
        db.close()


def _auth(username, ver=0):
    return {"Authorization": f"Bearer {create_access_token({'sub': username, 'ver': ver})}"}


def _code(env):
    return pyotp.TOTP(env.secret).now()


def _login(env, username):
    r = env.client.post("/api/v1/auth/login-json", json={"username": username, "password": PASSWORD, "code": _code(env)})
    return r


# ── token version ──────────────────────────────────────────────────────

def test_admin_reset_ends_the_users_existing_sessions(env):
    r = _login(env, "plain")
    assert r.status_code == 200, r.text
    old = r.json()
    assert env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old['access_token']}"}).status_code == 200
    r = env.client.put(f"/api/v1/users/{env.plain.id}", json={"password": "An0ther!passw0rd"},
                       headers={**_auth("root"), "X-MFA-Code": _code(env)})
    assert r.status_code == 200, r.text
    assert env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old['access_token']}"}).status_code == 401
    assert env.client.post("/api/v1/auth/refresh", json={"refresh_token": old["refresh_token"]}).status_code == 401
    # Tokens from before the column existed (no ver claim) count as version 0:
    # they keep working until the account's first reset, and end with it.
    assert env.client.get("/api/v1/auth/me",
                          headers={"Authorization": f"Bearer {create_access_token({'sub': 'root'})}"}).status_code == 200
    assert env.client.get("/api/v1/auth/me",
                          headers={"Authorization": f"Bearer {create_access_token({'sub': 'plain'})}"}).status_code == 401
    old_refresh = core_auth.create_refresh_token({"sub": "plain"})
    assert env.client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401


# ── e-mailed reset ─────────────────────────────────────────────────────

def test_forgot_says_nothing_without_mail_and_sends_a_single_use_link_with_it(env, monkeypatch):
    r = env.client.post("/api/v1/auth/forgot", json={"email": "plain@example.com"})
    assert r.status_code == 200 and r.json() == {"ok": True, "mail_configured": False}
    assert env.client.get("/api/v1/auth/recovery-options").json()["email_reset"] is False

    sent: list[tuple[str, str, str]] = []

    async def fake_send(db, to, subject, text):
        sent.append((to, subject, text))

    monkeypatch.setattr(mailer, "send", fake_send)
    r = env.client.put("/api/v1/auth-settings/mail", json={"host": "smtp.example.test", "port": 587,
                                                           "security": "starttls", "from_address": "nvr@example.test",
                                                           "username": "nvr", "password": "s3cret",
                                                           "site_url": "https://nvr.example.test/"},
                       headers=_auth("root"))
    assert r.status_code == 200 and r.json()["configured"] is True and r.json()["has_password"] is True
    assert r.json()["site_url"] == "https://nvr.example.test"
    assert "password" not in r.json()
    assert env.client.get("/api/v1/auth/recovery-options").json()["email_reset"] is True

    # Unknown address: same answer, nothing sent.
    r = env.client.post("/api/v1/auth/forgot", json={"email": "nobody@example.com"})
    assert r.json() == {"ok": True, "mail_configured": True} and sent == []
    r = env.client.post("/api/v1/auth/forgot", json={"email": "plain@example.com"},
                        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "nvr.example.test"})
    assert r.json() == {"ok": True, "mail_configured": True} and len(sent) == 1
    to, subject, text = sent[0]
    assert to == "plain@example.com" and "reset" in subject.lower()
    link = next(w for w in text.split() if w.startswith("https://nvr.example.test/reset-password?token="))
    token = parse_qs(urlparse(link).query)["token"][0]

    assert env.client.post("/api/v1/auth/reset", json={"token": token, "password": "short"}).status_code == 422
    r = env.client.post("/api/v1/auth/reset", json={"token": token, "password": "Fresh!passw0rd1"})
    assert r.status_code == 200 and r.json()["username"] == "plain"
    # Used once: the same link is dead.
    assert env.client.post("/api/v1/auth/reset", json={"token": token, "password": "Fresh!passw0rd2"}).status_code == 400
    env.db.expire_all()
    row = env.db.query(User).filter_by(username="plain").one()
    assert core_auth.verify_password("Fresh!passw0rd1", row.hashed_password) and row.token_version == 1


def _mail_on(env, monkeypatch, **extra):
    sent: list[str] = []

    async def fake_send(db, to, subject, text):
        sent.append(text)

    monkeypatch.setattr(mailer, "send", fake_send)
    r = env.client.put("/api/v1/auth-settings/mail",
                       json={"host": "smtp.example.test", "from_address": "nvr@example.test", **extra},
                       headers=_auth("root"))
    assert r.status_code == 200, r.text
    return sent


def _forgot(env, **headers):
    sso_router._forgot_calls.clear()
    r = env.client.post("/api/v1/auth/forgot", json={"email": "plain@example.com"}, headers=headers)
    assert r.json() == {"ok": True, "mail_configured": True}


def test_the_reset_link_is_not_built_on_what_the_request_says_its_host_is(env, monkeypatch):
    """The reset request is anonymous, and its Host and X-Forwarded-Host
    are the sender's to choose. A link built on them mails the account's
    owner a working reset token inside a link to the sender's server."""
    sent = _mail_on(env, monkeypatch, site_url="https://nvr.example.test")
    _forgot(env, **{"X-Forwarded-Host": "attacker.example", "X-Forwarded-Proto": "https"})
    _forgot(env, Host="attacker.example")
    _forgot(env, Origin="https://attacker.example")
    assert len(sent) == 3
    for text in sent:
        assert "attacker.example" not in text
        assert "https://nvr.example.test/reset-password?token=" in text


def test_with_no_site_address_no_reset_mail_is_sent_whatever_the_request_says(env, monkeypatch):
    """With nothing saved there is no address to trust, so no mail, and the
    answer does not say so. A private address is no exception: someone on
    the site's own network (or its tunnel) can name a machine of theirs,
    and the account's owner would be mailed a token inside a link to it."""
    sent = _mail_on(env, monkeypatch)
    _forgot(env, Host="attacker.example")
    _forgot(env, **{"X-Forwarded-Host": "attacker.example"})
    _forgot(env, Host="8.8.8.8")
    _forgot(env, Host="0.0.0.0")
    _forgot(env, Host="192.168.1.66:8443", **{"X-Forwarded-Proto": "https"})
    _forgot(env, **{"X-Forwarded-Host": "10.0.0.66"})
    _forgot(env, Host="100.115.30.123")
    _forgot(env, Host="127.0.0.1:9000")
    assert sent == []
    shown = env.client.get("/api/v1/auth-settings/mail", headers=_auth("root")).json()
    assert shown["link_origin"] == ""
    # Saved by an administrator, it is the address, and the settings say so.
    r = env.client.put("/api/v1/auth-settings/mail", json={"site_url": "http://192.168.1.20:8080"},
                       headers=_auth("root"))
    assert r.json()["link_origin"] == "http://192.168.1.20:8080"
    _forgot(env, Host="192.168.1.66")
    assert len(sent) == 1 and "http://192.168.1.20:8080/reset-password?token=" in sent[0]


def test_public_hostname_decides_the_reset_link_before_anything_else(env, monkeypatch):
    from core.config import settings

    sent = _mail_on(env, monkeypatch, site_url="https://old.example.test")
    monkeypatch.setattr(settings, "public_hostname", "cameras.example.org")
    _forgot(env, Host="attacker.example")
    assert len(sent) == 1 and "https://cameras.example.org/reset-password?token=" in sent[0]


@pytest.mark.parametrize("bad", [
    "nvr.example.test", "ftp://nvr.example.test", "https://nvr.example.test/login",
    "https://user:pw@nvr.example.test", "https://nvr.example.test?x=1", "https://", "javascript:alert(1)",
])
def test_the_site_address_is_a_scheme_and_a_host_and_nothing_else(env, bad):
    r = env.client.put("/api/v1/auth-settings/mail", json={"site_url": bad}, headers=_auth("root"))
    assert r.status_code == 422, (bad, r.text)
    assert env.client.get("/api/v1/auth-settings/mail", headers=_auth("root")).json()["site_url"] == ""


def test_the_site_address_keeps_its_port_and_is_the_administrators_to_set(env):
    r = env.client.put("/api/v1/auth-settings/mail", json={"site_url": "http://192.168.1.20:8080/"},
                       headers=_auth("root"))
    assert r.status_code == 200 and r.json()["site_url"] == "http://192.168.1.20:8080"
    assert env.client.put("/api/v1/auth-settings/mail", json={"site_url": "https://x.example"},
                          headers=_auth("plain")).status_code == 403


def test_reset_link_expires(env):
    expired = jwt.encode({"sub": "plain", "ver": 0, "type": "reset", "iat": datetime.now(UTC) - timedelta(hours=1),
                          "exp": datetime.now(UTC) - timedelta(minutes=1)},
                         core_auth.settings.secret_key, algorithm=core_auth.settings.algorithm)
    assert env.client.post("/api/v1/auth/reset", json={"token": expired, "password": "Fresh!passw0rd1"}).status_code == 400
    access = create_access_token({"sub": "plain", "ver": 0})     # an access token is not a reset token
    assert env.client.post("/api/v1/auth/reset", json={"token": access, "password": "Fresh!passw0rd1"}).status_code == 400


# ── OpenID Connect ─────────────────────────────────────────────────────

class FakeIdp:
    """Discovery, JWKS and token endpoints answered in process."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()).decode()
        pub = self.key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        self.jwks = {"keys": [{**jwk.construct(pub, "RS256").to_dict(), "kid": "k1", "use": "sig"}]}
        self.claims: dict = {}
        self.token_requests: list[dict] = []

    def id_token(self, nonce):
        now = datetime.now(UTC)
        return jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "nonce": nonce, "iat": now,
                           "exp": now + timedelta(minutes=5), **self.claims},
                          self.pem, algorithm="RS256", headers={"kid": "k1"})

    def client(self):
        idp = self

        class _Resp:
            def __init__(self, status, body):
                self.status_code, self._body = status, body
                self.text = str(body)

            def json(self):
                return self._body

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(self.status_code)

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, headers=None):
                if url.endswith("/.well-known/openid-configuration"):
                    return _Resp(200, {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/auth",
                                       "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/keys",
                                       "userinfo_endpoint": f"{ISSUER}/userinfo",
                                       "id_token_signing_alg_values_supported": ["RS256"],
                                       "code_challenge_methods_supported": ["S256"]})
                if url.endswith("/keys"):
                    return _Resp(200, idp.jwks)
                if url.endswith("/userinfo"):
                    return _Resp(200, {"sub": idp.claims.get("sub"), "groups": idp.claims.get("_userinfo_groups", [])})
                return _Resp(404, {})

            async def post(self, url, data=None, headers=None):
                idp.token_requests.append(dict(data or {}))
                nonce = idp.pending_nonce
                return _Resp(200, {"access_token": "at-" + secrets.token_hex(4), "id_token": idp.id_token(nonce),
                                   "token_type": "bearer"})

        return _Client()


@pytest.fixture
def idp(env, monkeypatch):
    fake = FakeIdp()
    monkeypatch.setattr(oidc, "_client", fake.client)
    r = env.client.put("/api/v1/auth-settings/oidc",
                       json={"enabled": True, "issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": "cs",
                             "button_label": "Company login", "default_role_id": env.viewer_role.id,
                             "role_claim": "groups",
                             # What the S1 upgrade made of the old "superuser values".
                             "role_map": {"nvr-admins": "admin", "nvr-superusers": "admin"}},
                       headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["has_client_secret"] is True and "client_secret" not in r.json()
    # The settings page redraws from this answer; its role picker needs the roles.
    assert {"id": env.viewer_role.id, "name": env.viewer_role.name} in r.json()["roles"]
    return fake


def _start(env, fake):
    r = env.client.get("/api/v1/auth/oidc/start", follow_redirects=False)
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith(f"{ISSUER}/auth?")
    assert q["response_type"] == ["code"] and q["client_id"] == [CLIENT_ID] and q["code_challenge_method"] == ["S256"]
    assert q["redirect_uri"] == ["https://nvr.example.test/api/v1/auth/oidc/callback"]
    fake.pending_nonce = q["nonce"][0]
    return q["state"][0]


def _finish(env, fake, state):
    r = env.client.get("/api/v1/auth/oidc/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert r.status_code == 302, r.text
    return parse_qs(urlparse(r.headers["location"]).query)


def test_sso_keeps_the_port_the_site_is_reached_on(env, idp):
    """#1339: a site reached on another port than 443 (a router forwarding
    8443) sends the provider, and then the browser, back to that port."""
    idp.claims = {"sub": "u-port", "email": "port@example.com", "groups": ["nvr-admins"]}
    via_8443 = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "nvr.example.test:8443"}
    r = env.client.get("/api/v1/auth/oidc/start", headers=via_8443, follow_redirects=False)
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == ["https://nvr.example.test:8443/api/v1/auth/oidc/callback"]
    idp.pending_nonce = q["nonce"][0]
    r = env.client.get("/api/v1/auth/oidc/callback", params={"code": "abc", "state": q["state"][0]},
                       headers=via_8443, follow_redirects=False)
    assert r.status_code == 302, r.text
    assert r.headers["location"].startswith("https://nvr.example.test:8443/login?sso=")


def test_public_origin_takes_the_port_a_proxy_sends_apart():
    from starlette.requests import Request

    from routers.sso import _public_origin

    def origin(**headers):
        scope = {"type": "http", "scheme": "http", "server": ("core", 8000), "path": "/",
                 "headers": [(k.lower().replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}
        return _public_origin(Request(scope))

    fwd = {"X_Forwarded_Proto": "https", "X_Forwarded_Host": "nvr.example.test"}
    assert origin(**fwd) == "https://nvr.example.test"
    assert origin(**fwd, X_Forwarded_Port="8443") == "https://nvr.example.test:8443"
    # The scheme's own port is left out, as browsers do: nothing changes on 443.
    assert origin(**fwd, X_Forwarded_Port="443") == "https://nvr.example.test"
    # A port in the host wins; a chain of proxies gives the first hop.
    assert origin(X_Forwarded_Proto="https", X_Forwarded_Host="nvr.example.test:9443",
                  X_Forwarded_Port="443") == "https://nvr.example.test:9443"
    assert origin(X_Forwarded_Proto="https", X_Forwarded_Host="a.example:8443, b.internal",
                  X_Forwarded_Port="8443, 443") == "https://a.example:8443"
    assert origin(X_Forwarded_Proto="https", X_Forwarded_Host="[2001:db8::5]",
                  X_Forwarded_Port="8443") == "https://[2001:db8::5]:8443"
    assert origin(X_Forwarded_Proto="https", X_Forwarded_Host="[2001:db8::5]:9443") == "https://[2001:db8::5]:9443"
    assert origin(**fwd, X_Forwarded_Port="not-a-port") == "https://nvr.example.test"


def test_nginx_forwards_the_host_with_its_port():
    """$host drops the port; $http_host is what the browser sent (#1339)."""
    import re

    conf = (_HERE.parent / "nginx" / "opennvr.conf").read_text(encoding="utf-8")
    assert re.search(r"proxy_set_header\s+X-Forwarded-Host\s+\$http_host;", conf)
    assert not re.search(r"proxy_set_header\s+X-Forwarded-Host\s+\$host;", conf)


def test_login_page_sees_the_offer_only_when_configured(env, idp):
    opts = env.client.get("/api/v1/auth/recovery-options").json()
    assert opts["oidc"] == {"enabled": True, "label": "Company login", "allow_local_login": True}


def test_oidc_creates_a_user_with_the_mapped_role_and_hands_off_a_one_time_code(env, idp):
    idp.claims = {"sub": "u-1", "email": "Jane@Example.com", "preferred_username": "jane",
                  "given_name": "Jane", "family_name": "Doe", "groups": ["nvr-admins"]}
    state = _start(env, idp)
    q = _finish(env, idp, state)
    assert "sso" in q and "sso_error" not in q, q
    assert idp.token_requests[-1]["grant_type"] == "authorization_code" and "code_verifier" in idp.token_requests[-1]
    assert idp.token_requests[-1]["client_secret"] == "cs"
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    assert r.status_code == 200, r.text
    tokens = r.json()
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}).json()
    assert me["username"] == "jane" and me["email"] == "jane@example.com" and me["auth_provider"] == "oidc"
    assert me["role_id"] == env.admin_role.id and me["is_superuser"] is False
    # The code is one-time.
    assert env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]}).status_code == 401
    # Signing in again finds the same account by subject, even with a new e-mail.
    # Single sign-on never makes a superuser, whatever the claim says.
    idp.claims = {**idp.claims, "email": "jane.doe@example.com", "groups": ["nvr-superusers"]}
    q = _finish(env, idp, _start(env, idp))
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["username"] == "jane" and me["is_superuser"] is False
    assert me["role_id"] == env.admin_role.id


def test_a_role_giving_full_access_wins_whatever_the_claim_order(env, idp):
    r = env.client.put("/api/v1/auth-settings/oidc",
                       json={"role_map": {"staff": "viewer", "nvr-admins": "admin"}},
                       headers=_auth("root"))
    assert r.status_code == 200, r.text
    idp.claims = {"sub": "u-kim", "email": "kim@example.com", "email_verified": True,
                  "preferred_username": "kim", "groups": ["staff", "nvr-admins"]}
    q = _finish(env, idp, _start(env, idp))
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role_id"] == env.admin_role.id and me["is_superuser"] is False


def test_oidc_links_an_existing_local_account_by_verified_email(env, idp):
    idp.claims = {"sub": "u-plain", "email": "plain@example.com", "email_verified": True, "groups": []}
    q = _finish(env, idp, _start(env, idp))
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["username"] == "plain"
    env.db.expire_all()
    row = env.db.query(User).filter_by(username="plain").one()
    # Linked, but still a password account: its e-mailed reset keeps working.
    assert row.oidc_subject == "u-plain" and row.auth_provider != "oidc"


def test_oidc_never_links_by_an_unverified_email(env, idp):
    for verified in (None, False, "false"):
        claims = {"sub": "u-attacker", "email": "plain@example.com", "groups": []}
        if verified is not None:
            claims["email_verified"] = verified
        idp.claims = claims
        q = _finish(env, idp, _start(env, idp))
        assert "sso" not in q and "not verified" in q["sso_error"][0], (verified, q)
    env.db.expire_all()
    row = env.db.query(User).filter_by(username="plain").one()
    assert row.oidc_subject is None and env.db.query(User).count() == 2      # nothing linked, nothing created


def test_oidc_never_signs_in_as_a_superuser_by_email(env, idp):
    # Even with a verified address: a superuser's TOTP is never traded for the provider's word.
    idp.claims = {"sub": "u-root", "email": "root@example.com", "email_verified": True, "groups": []}
    q = _finish(env, idp, _start(env, idp))
    assert "sso" not in q and "administrator" in q["sso_error"][0], q
    env.db.expire_all()
    assert env.db.query(User).filter_by(username="root").one().oidc_subject is None


def test_oidc_refuses_a_superuser_linked_before_linking_was_restricted(env, idp):
    env.root.oidc_issuer, env.root.oidc_subject, env.root.auth_provider = ISSUER, "u-old-link", "oidc"
    env.db.commit()
    idp.claims = {"sub": "u-old-link", "email": "root@example.com", "groups": []}
    q = _finish(env, idp, _start(env, idp))
    assert "sso" not in q and "administrator" in q["sso_error"][0], q
    assert _login(env, "root").status_code == 200        # the password door stays open


def test_oidc_refuses_a_bad_state_nonce_or_audience(env, idp):
    idp.claims = {"sub": "u-2", "email": "two@example.com"}
    state = _start(env, idp)
    q = _finish(env, idp, "not-the-state")
    assert "sso_error" in q
    idp.pending_nonce = "wrong"
    q = _finish(env, idp, state)
    assert "sso_error" in q and "nonce" in q["sso_error"][0]
    # Unknown user with auto_create off.
    env.client.put("/api/v1/auth-settings/oidc", json={"auto_create": False}, headers=_auth("root"))
    state = _start(env, idp)
    q = _finish(env, idp, state)
    assert "sso_error" in q and "no OpenNVR account" in q["sso_error"][0]


def test_sso_only_refuses_password_login_except_for_superusers(env, idp):
    env.client.put("/api/v1/auth-settings/oidc", json={"allow_local_login": False}, headers=_auth("root"))
    assert env.client.get("/api/v1/auth/recovery-options").json()["oidc"]["allow_local_login"] is False
    r = _login(env, "plain")
    assert r.status_code == 403 and "Company login" in r.json()["detail"]
    assert _login(env, "root").status_code == 200
    # Switching the provider off brings password login back for everyone.
    env.client.put("/api/v1/auth-settings/oidc", json={"enabled": False}, headers=_auth("root"))
    assert _login(env, "plain").status_code == 200


def test_oidc_settings_are_superuser_only_and_validated(env):
    assert env.client.get("/api/v1/auth-settings/oidc", headers=_auth("plain")).status_code in (401, 403)
    r = env.client.put("/api/v1/auth-settings/oidc", json={"enabled": True}, headers=_auth("root"))
    assert r.status_code == 422                     # no issuer / client id yet
    r = env.client.put("/api/v1/auth-settings/oidc", json={"default_role_id": 999}, headers=_auth("root"))
    assert r.status_code == 422
    r = env.client.get("/api/v1/auth-settings/oidc", headers=_auth("root"))
    assert r.status_code == 200 and [x["name"] for x in r.json()["roles"]] == ["admin", "viewer"]


def test_migration_chains_off_head():
    text = (_HERE / "migrations" / "versions" / "cc44dd55ee66_add_user_token_version_and_oidc.py").read_text()
    assert 'revision: str = "cc44dd55ee66"' in text
    assert 'down_revision: str | None = "bb33cc44dd55"' in text


def test_role_claims_may_be_a_list_a_string_or_a_map_of_roles():
    """Zitadel sends project roles as a map keyed by role name."""
    cfg = {"role_claim": "urn:zitadel:iam:org:project:roles"}
    zitadel = {"urn:zitadel:iam:org:project:roles": {"admin": {"3979": "zitadel.example"}, "viewer": {"3979": "zitadel.example"}}}
    assert sorted(oidc._claim_values(zitadel, cfg)) == ["admin", "viewer"]
    assert oidc._claim_values({"groups": ["a", "b"]}, {}) == ["a", "b"]
    assert oidc._claim_values({"groups": "a"}, {}) == ["a"]
    assert oidc._claim_values({}, {}) == []
    # Keycloak nests them; a claim whose name has dots is still found by name.
    keycloak = {"realm_access": {"roles": ["operator", "offline_access"]}}
    assert oidc._claim_values(keycloak, {"role_claim": "realm_access.roles"}) == ["operator", "offline_access"]
    auth0 = {"https://example.com/roles": ["admin"]}
    assert oidc._claim_values(auth0, {"role_claim": "https://example.com/roles"}) == ["admin"]
    assert oidc._claim_values(keycloak, {"role_claim": "realm_access.missing"}) == []


def test_oidc_new_user_matching_no_mapping_gets_the_viewer_role_not_the_first_role(env, idp):
    # The admin role has the lowest id here, as on every install.
    assert env.admin_role.id < env.viewer_role.id
    r = env.client.put("/api/v1/auth-settings/oidc", json={"default_role_id": None}, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["default_role_id"] is None
    idp.claims = {"sub": "u-9", "email": "nomap@example.com", "email_verified": True,
                  "preferred_username": "nomap", "groups": ["somewhere-else"]}
    q = _finish(env, idp, _start(env, idp))
    assert "sso" in q, q
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role_id"] == env.viewer_role.id and me["is_superuser"] is False


def test_oidc_finds_the_viewer_role_by_its_key_after_a_rename(env, idp):
    env.client.put("/api/v1/auth-settings/oidc", json={"default_role_id": None}, headers=_auth("root"))
    env.viewer_role.key = "viewer"
    env.viewer_role.name = "Read only"
    env.db.commit()
    idp.claims = {"sub": "u-11", "email": "nomap3@example.com", "email_verified": True,
                  "preferred_username": "nomap3", "groups": []}
    q = _finish(env, idp, _start(env, idp))
    assert "sso" in q, q
    r = env.client.post("/api/v1/auth/oidc/exchange", json={"code": q["sso"][0]})
    me = env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role_id"] == env.viewer_role.id and me["is_superuser"] is False


def test_oidc_with_no_viewer_role_and_no_default_refuses_rather_than_guess(env, idp):
    env.client.put("/api/v1/auth-settings/oidc", json={"default_role_id": None}, headers=_auth("root"))
    env.viewer_role.name = "renamed"
    env.db.commit()
    idp.claims = {"sub": "u-10", "email": "nomap2@example.com", "email_verified": True,
                  "preferred_username": "nomap2", "groups": []}
    q = _finish(env, idp, _start(env, idp))
    assert "sso_error" in q and "sso" not in q, q


# ── single sign-on takes back the roles it gave (#1334) ───────────────


def _sso_user(env, idp, claims):
    """Sign in through the provider with ``claims``; the account as stored."""
    from models import User

    idp.claims = {"sub": "u-take", "email": "take@example.com", "email_verified": True,
                  "preferred_username": "take", **claims}
    q = _finish(env, idp, _start(env, idp))
    assert "sso" in q, q
    env.db.expire_all()
    return env.db.query(User).filter(User.oidc_subject == "u-take").one()


def _extra(env, user):
    from models import UserExtraRole

    return sorted(r.role_id for r in env.db.query(UserExtraRole).filter_by(user_id=user.id))


def test_sso_takes_back_a_role_the_groups_no_longer_map(env, idp):
    from models import AuditLog

    user = _sso_user(env, idp, {"groups": ["nvr-admins"]})
    assert user.role_id == env.admin_role.id and user.sso_role_ids == [env.admin_role.id]
    user = _sso_user(env, idp, {"groups": []})
    assert user.role_id == env.viewer_role.id and user.sso_role_ids == []
    row = env.db.query(AuditLog).filter_by(action="user.roles.sso_removed").one()
    assert "admin" in row.details and "single sign-on" in row.details


def test_sso_takes_back_its_role_after_an_administrator_moved_it_to_the_extra_roles(env, idp):
    from models import UserExtraRole

    user = _sso_user(env, idp, {"groups": ["nvr-admins"]})
    # Made another role the main one: the role SSO gave is now an extra one.
    user.role_id = env.viewer_role.id
    env.db.add(UserExtraRole(user_id=user.id, role_id=env.admin_role.id))
    env.db.commit()
    user = _sso_user(env, idp, {"groups": ["somewhere-else"]})
    assert _extra(env, user) == [] and user.role_id == env.viewer_role.id


def test_sso_keeps_roles_an_administrator_added_by_hand(env, idp):
    from models import Role, UserExtraRole

    night = Role(name="night shift")
    env.db.add(night)
    env.db.commit()
    user = _sso_user(env, idp, {"groups": ["nvr-admins"]})
    env.db.add(UserExtraRole(user_id=user.id, role_id=night.id))
    env.db.commit()
    user = _sso_user(env, idp, {"groups": []})
    assert _extra(env, user) == [night.id] and user.role_id == env.viewer_role.id


def test_sso_changes_nothing_when_the_provider_sends_no_role_claim(env, idp):
    user = _sso_user(env, idp, {"groups": ["nvr-admins"]})
    # No "groups" in the id_token, nor in userinfo, where providers often put them.
    user = _sso_user(env, idp, {"_userinfo_groups": None})
    assert user.role_id == env.admin_role.id and user.sso_role_ids == [env.admin_role.id]
    # Userinfo saying "no groups" is an answer: the role goes.
    user = _sso_user(env, idp, {})
    assert user.role_id == env.viewer_role.id


def test_an_account_linked_before_the_upgrade_loses_nothing_at_its_first_sign_in(env, idp):
    # Linked before sso_role_ids existed: its role may be the administrator's
    # doing, so the first sign-in only records what the provider gives.
    env.plain.role_id = env.admin_role.id
    env.plain.oidc_issuer, env.plain.oidc_subject = ISSUER, "u-take"
    env.db.commit()
    user = _sso_user(env, idp, {"groups": []})
    assert user.id == env.plain.id and user.role_id == env.admin_role.id
    assert user.sso_role_ids == []


def test_sso_role_ids_migration_chains_off_one_superuser():
    text = (_HERE / "migrations" / "versions" / "d4f6a8c0e2b4_sso_role_ids.py").read_text()
    assert 'revision = "d4f6a8c0e2b4"' in text and 'down_revision = "c3e5a7b9d1f2"' in text


def test_a_role_the_provider_gives_has_no_end_date(env, idp):
    from datetime import UTC, datetime, timedelta

    user = _sso_user(env, idp, {"groups": []})            # the default role
    user.role_expires_at = datetime.now(UTC) + timedelta(days=1)
    env.db.commit()
    user = _sso_user(env, idp, {"groups": ["nvr-admins"]})
    assert user.role_id == env.admin_role.id and user.role_expires_at is None
