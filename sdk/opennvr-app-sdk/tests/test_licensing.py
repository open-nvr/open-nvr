# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""opennvr_app_sdk.licensing: signed licences, trials, the store and the gate."""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from opennvr_app_sdk import AlertDispatcher, AppManifest, Detector, StdoutChannel  # noqa: E402
from opennvr_app_sdk import licensing as L  # noqa: E402
from opennvr_app_sdk.contract import call_license_verifier  # noqa: E402
from opennvr_app_sdk.licensing import cli  # noqa: E402

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TERMS = {"days": 30, "limits": {"sites": 1, "cameras": 4}}
CAPS = {"days": 45, "limits": {"sites": 3, "cameras": 16}}


class Store(dict):
    def get(self, name):
        return super().get(name)

    def set(self, name, value):
        self[name] = value


@pytest.fixture
def keys():
    priv = Ed25519PrivateKey.generate()
    return priv, {"k1": priv.public_key()}


def _lic(priv, **kw):
    payload = {"kid": "k1", "lid": "L1", "licensee": "Acme", "features": ["sites"],
               "limits": {"sites": 10}, "iat": int(NOW.timestamp()),
               "exp": int((NOW + timedelta(days=365)).timestamp()), "trial": False, **kw}
    return L.sign_licence(priv, payload)


# ── signed licences (moved from opennvr-pro-common, same behaviour) ──────


def test_a_signed_licence_is_valid_for_its_feature(keys):
    priv, pub = keys
    v = L.check(_lic(priv), feature="sites", keys=pub, store=Store(), now=NOW)
    assert v["valid"] and v["plan"] == "pro" and v["limits"] == {"sites": 10}
    assert v["expires_at"].startswith("2027-12-01") and "Acme" in v["message"]


def test_a_licence_for_another_feature_or_with_another_key_is_refused(keys):
    priv, pub = keys
    assert not L.check(_lic(priv, features=["other"]), feature="sites", keys=pub, store=Store(), now=NOW)["valid"]
    other = Ed25519PrivateKey.generate()
    assert not L.check(_lic(other), feature="sites", keys=pub, store=Store(), now=NOW)["valid"]
    assert not L.check(_lic(priv, kid="k9"), feature="sites", keys=pub, store=Store(), now=NOW)["valid"]


def test_a_tampered_licence_is_refused(keys):
    priv, pub = keys
    head, _body, sig = _lic(priv).split(".")
    forged = L.sign_licence(Ed25519PrivateKey.generate(), {"kid": "k1", "features": ["sites"]}).split(".")[1]
    assert not L.check(f"{head}.{forged}.{sig}", feature="sites", keys=pub, store=Store(), now=NOW)["valid"]
    assert not L.check("garbage", feature="sites", keys=pub, store=Store(), now=NOW)["valid"]


def test_expired_and_revoked_licences_are_refused(keys):
    priv, pub = keys
    v = L.check(_lic(priv, exp=int((NOW - timedelta(days=1)).timestamp())), feature="sites", keys=pub,
                store=Store(), now=NOW)
    assert not v["valid"] and "expired" in v["message"]
    assert not L.check(_lic(priv), feature="sites", keys=pub, store=Store(), now=NOW,
                       revoked=frozenset({"L1"}))["valid"]


def test_a_trial_runs_from_its_first_start_and_ends(keys):
    _, pub = keys
    store = Store()
    v = L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, now=NOW)
    assert v["valid"] and v["plan"] == "trial" and v["limits"] == TERMS["limits"]
    assert v["expires_at"].startswith("2026-12-31")
    v = L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, now=NOW + timedelta(days=10))
    assert v["valid"] and v["expires_at"].startswith("2026-12-31")
    v = L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, now=NOW + timedelta(days=31))
    assert not v["valid"] and "ended" in v["message"]


def test_a_reinstalled_app_cannot_start_the_trial_again(keys):
    _, pub = keys
    previous = {"status": "valid", "plan": "trial", "expires_at": "2026-12-10T00:00:00Z"}
    v = L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=TERMS, previous=previous, now=NOW)
    assert v["valid"] and v["expires_at"].startswith("2026-12-10")
    v = L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=TERMS, previous=previous,
                now=NOW + timedelta(days=15))
    assert not v["valid"]


def test_no_trial_without_terms(keys):
    _, pub = keys
    assert not L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=None, now=NOW)["valid"]


def test_a_clock_set_back_is_not_trusted(keys):
    priv, pub = keys
    store = Store()
    assert L.check(_lic(priv), feature="sites", keys=pub, store=store, now=NOW)["valid"]
    v = L.check(_lic(priv), feature="sites", keys=pub, store=store, now=NOW - timedelta(days=2))
    assert not v["valid"] and "clock" in v["message"]
    assert L.check(_lic(priv), feature="sites", keys=pub, store=store, now=NOW - timedelta(minutes=5))["valid"]


def test_cores_lasting_trial_record_wins_even_after_another_verdict(keys):
    _, pub = keys
    previous = {"status": "invalid", "plan": None, "expires_at": None, "trial_until": "2026-12-10T00:00:00+00:00"}
    v = L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=TERMS, previous=previous,
                now=NOW + timedelta(days=15))
    assert not v["valid"] and "ended" in v["message"]


def test_a_licence_for_one_server_works_only_there(keys):
    priv, pub = keys
    tok = _lic(priv, server="ABCD-EFGH-JKLM-NPQR")
    assert L.check(tok, feature="sites", keys=pub, store=Store(), server_id="abcd-efgh-jklm-npqr", now=NOW)["valid"]
    other = L.check(tok, feature="sites", keys=pub, store=Store(), server_id="ZZZZ-EFGH-JKLM-NPQR", now=NOW)
    assert not other["valid"] and "ABCD-EFGH-JKLM-NPQR" in other["message"] and "ZZZZ" in other["message"]
    old_core = L.check(tok, feature="sites", keys=pub, store=Store(), server_id=None, now=NOW)
    assert not old_core["valid"] and "Update OpenNVR" in old_core["message"]


def test_a_licence_for_any_server_needs_no_server_id(keys):
    priv, pub = keys
    assert L.check(_lic(priv), feature="sites", keys=pub, store=Store(), server_id="ANY", now=NOW)["valid"]
    assert L.check(_lic(priv), feature="sites", keys=pub, store=Store(), now=NOW)["valid"]


def test_the_server_cannot_be_edited_out_of_a_licence(keys):
    priv, pub = keys
    head, _body, sig = _lic(priv, server="ABCD-EFGH-JKLM-NPQR").split(".")
    unbound = _lic(priv).split(".")[1]
    assert not L.check(f"{head}.{unbound}.{sig}", feature="sites", keys=pub, store=Store(), now=NOW)["valid"]


def _trial_lic(priv, days=30, **kw):
    iat = int(NOW.timestamp())
    payload = {"kid": "t1", "lid": "T1", "licensee": "Prospect", "features": ["sites"],
               "limits": {"sites": 3, "cameras": 16}, "iat": iat, "exp": iat + days * 86400,
               "trial": True, "server": "AAAA-BBBB-CCCC-DDDD", **kw}
    return L.sign_licence(priv, payload)


def _check_trial(tok, pub_full, tpub, caps=CAPS, **kw):
    return L.check(tok, feature="sites", keys=pub_full, trial_keys={"t1": tpub}, trial_caps=caps,
                   store=Store(), server_id="AAAA-BBBB-CCCC-DDDD", now=NOW, **kw)


def test_a_trial_key_signs_a_capped_trial_for_one_server(keys):
    _priv, pub = keys
    tpriv = Ed25519PrivateKey.generate()
    v = _check_trial(_trial_lic(tpriv), pub, tpriv.public_key())
    assert v["valid"] and v["plan"] == "trial" and v["limits"] == {"sites": 3, "cameras": 16}
    assert v["expires_at"].startswith("2026-12-31")


def test_a_trial_key_cannot_sign_more_than_a_capped_trial(keys):
    _priv, pub = keys
    tpriv = Ed25519PrivateKey.generate()
    tpub = tpriv.public_key()
    bad = {
        "a full licence": _trial_lic(tpriv, trial=False),
        "no server": _trial_lic(tpriv, server=None),
        "too long": _trial_lic(tpriv, days=60),
        "no end": _trial_lic(tpriv, exp=None),
        "too many cameras": _trial_lic(tpriv, limits={"sites": 3, "cameras": 50}),
        "no camera limit": _trial_lic(tpriv, limits={"sites": 3}),
        "an unknown limit": _trial_lic(tpriv, limits={"sites": 3, "cameras": 16, "other": 1}),
    }
    for why, tok in bad.items():
        v = _check_trial(tok, pub, tpub)
        assert not v["valid"] and "trial key may not" in v["message"], why


def test_the_full_key_is_not_capped_and_a_trial_kid_cannot_shadow_it(keys):
    priv, pub = keys
    v = _check_trial(_lic(priv, limits={"cameras": 500}), pub, Ed25519PrivateKey.generate().public_key())
    assert v["valid"] and v["plan"] == "pro"
    tpriv = Ed25519PrivateKey.generate()
    v = L.check(_lic(tpriv), feature="sites", keys=pub, trial_keys={"k1": tpriv.public_key()}, trial_caps=CAPS,
                store=Store(), now=NOW)
    assert not v["valid"]


# ── S1: a forged trial record ────────────────────────────────────────────


def test_a_far_future_trial_record_is_refused_with_or_without_a_store(keys):
    _, pub = keys
    forged = {"status": "valid", "plan": "trial", "expires_at": None,
              "trial_until": (NOW + timedelta(days=3650)).isoformat()}
    v = L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=TERMS, trial_caps=CAPS,
                previous=forged, now=NOW)
    assert not v["valid"] and "not valid" in v["message"]
    store = Store()
    assert L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, now=NOW)["valid"]
    v = L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, previous=forged, now=NOW)
    assert not v["valid"] and "not valid" in v["message"]


def test_a_genuine_extended_trial_record_is_not_called_forged(keys):
    # Core records the end of a signed 30-day extended trial too; with 14-day
    # built-in terms, that record is still a real one.
    _, pub = keys
    terms14 = {"days": 14, "limits": {"cameras": 4}}
    previous = {"status": "valid", "plan": "trial", "trial_until": (NOW + timedelta(days=29)).isoformat()}
    v = L.check("trial", feature="sites", keys=pub, store=Store(), trial_terms=terms14, trial_caps=CAPS,
                previous=previous, now=NOW)
    assert v["valid"]
    # ...and it is not lengthened: a rebuilt start is never later than now.
    assert v["expires_at"].startswith("2026-12-15")


def test_a_trial_start_in_the_future_is_refused(keys):
    _, pub = keys
    store = Store({"trial_started:sites": (NOW + timedelta(days=400)).isoformat()})
    v = L.check("trial", feature="sites", keys=pub, store=store, trial_terms=TERMS, now=NOW)
    assert not v["valid"] and "not valid" in v["message"]


# ── S2: caps without limits ──────────────────────────────────────────────


def test_trial_keys_without_full_caps_accept_nothing(keys):
    _priv, pub = keys
    tpriv = Ed25519PrivateKey.generate()
    no_limits = _trial_lic(tpriv, limits={})
    for caps in (None, {}, {"days": 45}, {"days": 45, "limits": {}}, {"days": 0, "limits": {"cameras": 16}}):
        v = _check_trial(no_limits, pub, tpriv.public_key(), caps=caps)
        assert not v["valid"] and "trial key may not" in v["message"], caps


def test_make_verifier_refuses_to_start_with_unusable_caps(keys, tmp_path):
    _, pub = keys
    store = L.FileTrialStore(tmp_path / "l.json")
    tkeys = {"t1": Ed25519PrivateKey.generate().public_key()}
    for caps in (None, {"days": 45}, {"days": 45, "limits": {}}):
        with pytest.raises(ValueError, match="trial_caps"):
            L.make_verifier("sites", keys=pub, store=store, trial_keys=tkeys, trial_caps=caps)
    with pytest.raises(ValueError, match="trial_terms"):
        L.make_verifier("sites", keys=pub, store=store, trial_terms={"days": 0})
    L.make_verifier("sites", keys=pub, store=store, trial_keys=tkeys, trial_caps=CAPS)


# ── the store, the verifier and the gate ─────────────────────────────────


def test_the_file_store_survives_a_restart(tmp_path):
    path = tmp_path / "data" / "licence.json"
    s = L.FileTrialStore(path)
    assert s.get("x") is None
    s.set("x", "1")
    s.set("y", "2")
    assert L.FileTrialStore(path).get("x") == "1" and L.FileTrialStore(path).get("y") == "2"
    path.write_text("not json")
    assert L.FileTrialStore(path).get("x") is None


def test_the_verifier_starts_and_ends_a_trial_and_feeds_the_gate(keys, tmp_path):
    _, pub = keys
    clock = [NOW]
    store = L.FileTrialStore(tmp_path / "licence.json")
    gate = L.Gate(store, clock=lambda: clock[0])
    verify = L.make_verifier("my-app", keys=pub, store=store, gate=gate, clock=lambda: clock[0],
                             trial_terms={"days": 14, "limits": {"cameras": 4}})
    assert not gate.allowed()                       # nothing yet: no
    v = verify("trial", previous=None, server_id="AAAA-BBBB-CCCC-DDDD")
    assert v["valid"] and v["plan"] == "trial"
    assert gate.allowed() and gate.limit("cameras") == 4 and gate.status()["days_left"] == 14
    clock[0] = NOW + timedelta(days=14, seconds=1)  # past the end: no, at once
    assert not gate.allowed()
    assert gate.status()["days_left"] == 0


def test_the_gate_follows_cores_view_and_keeps_it_across_a_restart(tmp_path):
    path = tmp_path / "licence.json"
    gate = L.Gate(L.FileTrialStore(path), clock=lambda: NOW)
    gate.update({"status": "valid", "plan": "pro", "expires_at": None, "limits": {"cameras": 16}})
    assert gate.allowed() and gate.limit("cameras") == 16
    again = L.Gate(L.FileTrialStore(path), clock=lambda: NOW)   # restarted, before any poll
    assert again.allowed() and again.limit("cameras") == 16
    for view in ({"status": "unverified"}, {"status": "none"}, {"status": "invalid", "plan": "trial"},
                 {"valid": False}):
        again.update(view)
        assert not again.allowed(), view
    assert gate.limit("nothing") is None


def test_the_gate_stops_at_expiry_and_distrusts_a_clock_set_back(tmp_path):
    clock = [NOW]
    gate = L.Gate(L.FileTrialStore(tmp_path / "l.json"), clock=lambda: clock[0])
    gate.update({"status": "valid", "plan": "trial", "expires_at": "2026-12-15T00:00:00Z"})
    assert gate.allowed()
    clock[0] = NOW + timedelta(days=3)
    assert gate.allowed()
    clock[0] = datetime(2026, 12, 15, tzinfo=UTC)  # the end: no, at once
    assert not gate.allowed()
    clock[0] = NOW                                 # set back past what it saw: still no
    assert not gate.allowed()
    # A small drift back is fine while the verdict still runs.
    gate.update({"status": "valid", "plan": "pro", "expires_at": None})
    clock[0] = datetime(2026, 12, 15, tzinfo=UTC) - timedelta(minutes=5)
    assert gate.allowed()


# ── OpenNVR's keys ───────────────────────────────────────────────────────


def _fingerprint(raw_b64: str) -> str:
    return hashlib.sha256(base64.urlsafe_b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))).hexdigest()[:16]


def test_opennvr_keys_are_the_ones_published():
    # A change here changes which licences every OpenNVR app accepts: it
    # must be deliberate (CODEOWNERS), and each product pins these too.
    assert {k: _fingerprint(v) for k, v in L.OPENNVR_KEYS_B64.items()} == {"k1": "d21f8bcd0e6c9395"}
    assert {k: _fingerprint(v) for k, v in L.OPENNVR_TRIAL_KEYS_B64.items()} == {"t1": "3bf96d69f80d92f1"}
    assert set(L.OPENNVR_KEYS) == {"k1"} and set(L.OPENNVR_TRIAL_KEYS) == {"t1"}
    assert L.OPENNVR_REVOKED == frozenset()


# ── the CLI ──────────────────────────────────────────────────────────────


def test_the_cli_needs_a_server_or_says_any_and_reads_the_key_from_stdin(tmp_path, capsys, monkeypatch):
    cli.main(["keygen", "--out", str(tmp_path / "k")])
    capsys.readouterr()
    base = ["sign", "--key", str(tmp_path / "k.key"), "--kid", "k1", "--licensee", "Acme", "--features", "sites"]
    with pytest.raises(SystemExit):
        cli.main(base)
    capsys.readouterr()
    assert cli.main([*base, "--server", "abcd-efgh-jklm-npqr"]) == 0
    tok = capsys.readouterr().out.strip()
    assert '"server":"ABCD-EFGH-JKLM-NPQR"' in L._core._b64d(tok.split(".")[1]).decode()
    assert cli.main([*base, "--any-server"]) == 0
    assert "server" not in L._core._b64d(capsys.readouterr().out.strip().split(".")[1]).decode()
    pem = (tmp_path / "k.key").read_bytes()
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=SimpleNamespace(read=lambda: pem)))
    stdin_args = ["sign", "--key", "-", "--kid", "k1", "--licensee", "Acme", "--features", "sites", "--any-server"]
    assert cli.main(stdin_args) == 0
    tok = capsys.readouterr().out.strip()
    priv = serialization.load_pem_private_key(pem, None)
    assert L.check(tok, feature="sites", keys={"k1": priv.public_key()}, store=Store(), now=datetime.now(UTC))["valid"]


# ── the manifest and the verify route ────────────────────────────────────


def _manifest(**over):
    base = dict(id="paid-app", name="Paid", version="1.0.0", category="test", summary="t",
                requires_tasks=[], subscribes="opennvr.inference.>", pricing="paid", entitlement="license_key")
    base.update(over)
    return AppManifest(**base)


def test_the_manifest_carries_trial_terms():
    m = _manifest(trial={"days": 14, "limits": {"cameras": 4}})
    assert m.to_dict()["trial"] == {"days": 14, "limits": {"cameras": 4}}
    assert _manifest().to_dict()["trial"] is None
    for bad in ({"days": 0}, {"days": "14"}, {"days": 14, "limits": {"cameras": -1}},
                {"days": 14, "limits": {"cameras": 1.5}}, {"days": 14, "extra": 1}, [14]):
        with pytest.raises(ValueError, match="trial"):
            _manifest(trial=bad)
    with pytest.raises(ValueError, match="license_key"):
        _manifest(entitlement="none", trial={"days": 14})


def test_previous_and_server_id_reach_a_verifier_that_takes_them():
    seen = {}

    def new_style(key, *, previous=None, server_id=None):
        seen.update(key=key, previous=previous, server_id=server_id)
        return {"valid": True}

    def old_style(key):
        seen.update(old=key)
        return {"valid": True}

    def any_kwargs(key, **kw):
        seen.update(kw=kw)
        return {"valid": True}

    call_license_verifier(new_style, "K", previous={"plan": "trial"}, server_id="S")
    assert seen == {"key": "K", "previous": {"plan": "trial"}, "server_id": "S"}
    call_license_verifier(old_style, "K2", previous={}, server_id="S")
    assert seen["old"] == "K2"
    call_license_verifier(any_kwargs, "K3", previous=None, server_id="S")
    assert seen["kw"] == {"previous": None, "server_id": "S"}


class _Gated(Detector):
    manifest = _manifest(id="gated", trial={"days": 14, "limits": {"cameras": 4}})
    got: dict = {}

    def on_detections(self, *a):
        pass

    def verify_license(self, license_key, *, previous=None, server_id=None):
        _Gated.got = {"key": license_key, "previous": previous, "server_id": server_id}
        return {"valid": True, "plan": "trial"}


def test_the_verify_route_passes_cores_previous_and_server_id(monkeypatch):
    monkeypatch.setenv("OPENNVR_INTERNAL_API_KEY", "site")
    cfg = SimpleNamespace(contract_port=0, contract_bind_host="127.0.0.1",
                          nats_url="nats://x", nats_token=None, opennvr_token=None)
    app = _Gated(cfg, AlertDispatcher([StdoutChannel()]))
    server = app.start_contract_server()
    try:
        body = {"license_key": "trial", "previous": {"plan": "trial", "trial_until": "2026-12-10T00:00:00Z"},
                "server_id": "AAAA-BBBB-CCCC-DDDD"}
        r = httpx.post(f"http://127.0.0.1:{server.port}/entitlement/verify", content=json.dumps(body),
                       headers={"X-Internal-Api-Key": "site", "Content-Type": "application/json"})
        assert r.status_code == 200 and r.json()["valid"] is True
        assert _Gated.got == {"key": "trial", "previous": body["previous"], "server_id": "AAAA-BBBB-CCCC-DDDD"}
    finally:
        app.stop_contract_server()
