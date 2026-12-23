# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Issue #371 — adapter registrations must survive a KAI-C restart.

The failure this guards against: an app overlay's ONE-SHOT registrar
registers ``fast_plate_ocr`` at install time and exits; the registry was
in-memory only, so the next ``opennvr-core`` restart forgot the adapter,
every plate read 404'd, and nothing anywhere said so.

The fix has three legs, each tested here:

1. runtime registrations (and their permission grants) are persisted to
   a receipt file and restored on boot;
2. registrations that CANNOT complete yet — a seed or restored adapter
   whose container is still booting — are queued and retried by the poll
   loop instead of being dropped forever;
3. the unregistered-but-expected state is visible
   (``pending_registrations`` / the ``deferred`` field on the listing).

Plus the safety property that must hold through all of it: restore
re-applies ONLY the operator's recorded grants, intersected against the
freshly-declared key set — a restart must never widen approval.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import logging

import pytest

from kai_c.audit import AuditEventType, AuditStore
from kai_c.persistence import RegistryStateStore
from kai_c.registry import AdapterRegistry

from test_registry import _StubAdapter, _base_caps  # reuse the stub kit


@pytest.fixture
def audit(tmp_path: Path) -> AuditStore:
    return AuditStore(path=str(tmp_path / "audit.jsonl"))


def _store(tmp_path: Path) -> RegistryStateStore:
    return RegistryStateStore(tmp_path / "state")


def _registry_for(stub: _StubAdapter, audit: AuditStore,
                  store: RegistryStateStore | None) -> AdapterRegistry:
    transport = httpx.MockTransport(stub.respond)
    return AdapterRegistry(
        sovereignty_mode="local_only", audit=audit,
        http_client=httpx.AsyncClient(transport=transport),
        poll_interval_seconds=999,
        state_store=store,
    )


class _DownThenUpStub(_StubAdapter):
    """Refuses connections until ``bring_up()`` — the adapter container
    that boots slower than KAI-C."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.up = False

    def bring_up(self) -> None:
        self.up = True

    async def respond(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("connection refused", request=request)
        return await super().respond(request)


# ── The state store itself ─────────────────────────────────────────


def test_store_roundtrip(tmp_path: Path):
    store = _store(tmp_path)
    entries = [{"name": "fast_plate_ocr",
                "url": "http://ocr:9004",
                "granted_permissions": ["gpu"]}]
    store.save(entries)
    assert store.load() == entries


def test_store_missing_file_is_empty(tmp_path: Path):
    assert _store(tmp_path).load() == []


def test_store_disabled_is_inert(tmp_path: Path):
    store = RegistryStateStore(None)
    store.save([{"name": "x", "url": "http://x", "granted_permissions": []}])
    assert store.load() == []
    assert not store.enabled


def test_store_corrupt_file_degrades_to_empty(tmp_path: Path):
    store = _store(tmp_path)
    store.save([{"name": "a", "url": "http://a", "granted_permissions": []}])
    assert store.path is not None
    store.path.write_text("{not json", encoding="utf-8")
    # Corrupt state must mean "nothing persisted", never a crash.
    assert store.load() == []


def test_store_load_drops_malformed_entries(tmp_path: Path):
    store = _store(tmp_path)
    assert store.path is not None
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({"version": 1, "adapters": [
        {"name": "good", "url": "http://good", "granted_permissions": ["gpu", 7]},
        {"name": "", "url": "http://nameless"},
        {"url": "http://no-name"},
        {"name": "no-url"},
        "not-a-dict",
    ]}), encoding="utf-8")
    loaded = store.load()
    assert loaded == [
        {"name": "good", "url": "http://good", "granted_permissions": ["gpu"]}
    ]


def test_store_save_survives_unwritable_dir(tmp_path: Path, caplog):
    target = tmp_path / "ro"
    target.mkdir()
    target.chmod(0o500)
    store = RegistryStateStore(target)
    try:
        # Must warn, must not raise — a full disk cannot break a grant.
        store.save([{"name": "a", "url": "http://a",
                     "granted_permissions": []}])
    finally:
        target.chmod(0o700)


# ── Persist on register / forget on deregister ─────────────────────


@pytest.mark.asyncio
async def test_runtime_registration_is_persisted(tmp_path: Path, audit):
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("fast_plate_ocr", stub.url)
    assert store.load() == [{
        "name": "fast_plate_ocr", "url": stub.url,
        "granted_permissions": [],
    }]
    await reg.aclose()


def _receipts(reg: AdapterRegistry) -> dict[str, str | None]:
    return {a["name"]: a["receipt"] for a in reg.list_summaries()}


def _break_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(src, dst):
        raise PermissionError(13, "Permission denied", str(dst))

    monkeypatch.setattr("kai_c.persistence.os.replace", refuse)


@pytest.mark.asyncio
async def test_failed_receipt_write_is_audited_and_listed(
    tmp_path: Path, audit, monkeypatch
):
    """Issue #941: a registration whose receipt never reached the disk
    was acknowledged, served for two hours and forgotten at the next
    restart, and only kai-c.log knew."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("clip", stub.url)
    assert _receipts(reg) == {"clip": "saved"}

    with monkeypatch.context() as broken:
        _break_writes(broken)
        await reg.register("insightface_attendly", stub.url)

    assert _receipts(reg) == {"clip": "saved", "insightface_attendly": "unsaved"}
    [event] = audit.filter(event_type=AuditEventType.ADAPTER_RECEIPT_UNSAVED)
    assert event["adapter"] == "insightface_attendly"
    assert event["path"] == str(store.path)
    assert "Permission denied" in event["error"]

    # The next write that succeeds carries the missed receipt with it.
    await reg.register("text-embed", stub.url)
    assert set(_receipts(reg).values()) == {"saved"}
    assert {e["name"] for e in store.load()} == {
        "clip", "insightface_attendly", "text-embed"
    }
    await reg.aclose()


@pytest.mark.asyncio
async def test_failed_grant_and_deregister_writes_are_audited(
    tmp_path: Path, audit, monkeypatch
):
    """A lost grant brings the adapter back as pending, and a lost
    deregistration brings it back at all."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    reg = _registry_for(stub, audit, _store(tmp_path))
    await reg.register("a", stub.url)
    _break_writes(monkeypatch)

    reg.grant_permissions("a", ["gpu"], actor="operator")
    assert _receipts(reg) == {"a": "unsaved"}
    await reg.deregister("a")

    events = audit.filter(event_type=AuditEventType.ADAPTER_RECEIPT_UNSAVED)
    assert [e["adapter"] for e in events] == ["a", "a"]
    await reg.aclose()


def _unsaved_events(audit) -> list[tuple[str, str]]:
    return [
        (e["adapter"], e["change"])
        for e in audit.filter(event_type=AuditEventType.ADAPTER_RECEIPT_UNSAVED)
    ]


@pytest.mark.asyncio
async def test_failed_removal_is_listed_though_the_adapter_is_gone(
    tmp_path: Path, audit, monkeypatch
):
    """A removal that did not reach the disk leaves no row to mark, and
    the rows that remain are all saved. It has to show somewhere, or the
    listing gives an all-clear for an adapter a restart brings back."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("a", stub.url)
    await reg.register("b", stub.url)
    assert reg.unsaved_receipts() == []

    with monkeypatch.context() as broken:
        _break_writes(broken)
        await reg.deregister("a")

    assert _receipts(reg) == {"b": "saved"}
    assert {e["name"] for e in store.load()} == {"a", "b"}
    assert reg.unsaved_receipts() == [{"name": "a", "change": "removed"}]

    # A later write that succeeds clears it.
    await reg.register("c", stub.url)
    assert reg.unsaved_receipts() == []
    assert {e["name"] for e in store.load()} == {"b", "c"}
    await reg.aclose()


@pytest.mark.asyncio
async def test_a_lasting_failure_is_audited_once_per_change(
    tmp_path: Path, audit, monkeypatch
):
    """While the folder stays unwritable every write fails. Each one
    must not report again the adapters an earlier one already did."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    reg = _registry_for(stub, audit, _store(tmp_path))
    await reg.register("a", stub.url)
    _break_writes(monkeypatch)

    await reg.deregister("a")
    for name in ("c", "d"):
        await reg.register(name, stub.url)
    assert _unsaved_events(audit) == [
        ("a", "removed"), ("c", "added"), ("d", "added"),
    ]

    # A further change to an adapter already reported is new information.
    reg.grant_permissions("c", ["gpu"], actor="operator")
    assert _unsaved_events(audit)[3:] == [("c", "added")]
    assert reg.unsaved_receipts() == [
        {"name": "a", "change": "removed"},
        {"name": "c", "change": "added"},
        {"name": "d", "change": "added"},
    ]
    await reg.aclose()


@pytest.mark.asyncio
async def test_a_seed_taking_over_a_receipt_is_not_reported(
    tmp_path: Path, audit, monkeypatch
):
    """The stale receipt of a name a seed now holds loses nothing at a
    restart: the seed registers from configuration and wins."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    first = _registry_for(stub, audit, _store(tmp_path))
    await first.register("default", stub.url)
    await first.register("a", stub.url)
    await first.aclose()

    _break_writes(monkeypatch)
    reg = _registry_for(stub, audit, _store(tmp_path))
    await reg.register("default", stub.url, source="seed")
    reg.restore_persisted()
    await reg.retry_pending()

    assert _unsaved_events(audit) == []
    assert reg.unsaved_receipts() == []
    assert _receipts(reg) == {"default": None, "a": "saved"}
    await reg.aclose()


@pytest.mark.asyncio
async def test_waiting_adapters_and_the_permission_view_carry_the_receipt(
    tmp_path: Path, audit, monkeypatch
):
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    reg = _registry_for(stub, audit, _store(tmp_path))
    await reg.register("a", stub.url)
    reg.defer("down", "http://127.0.0.1:9101", source="runtime")
    reg.defer("booting", "http://127.0.0.1:9102", source="seed")
    waiting = {p["name"]: p["receipt"] for p in reg.pending_registrations()}
    assert waiting == {"down": "saved", "booting": None}
    assert reg.permissions_view("a")["receipt"] == "saved"

    _break_writes(monkeypatch)
    reg.grant_permissions("a", ["gpu"], actor="operator")
    reg.defer("late", "http://127.0.0.1:9103", source="runtime")
    waiting = {p["name"]: p["receipt"] for p in reg.pending_registrations()}
    assert waiting == {"down": "saved", "booting": None, "late": "unsaved"}
    assert reg.permissions_view("a")["receipt"] == "unsaved"
    await reg.aclose()


@pytest.mark.asyncio
async def test_receipt_is_null_when_none_is_kept(tmp_path: Path, audit):
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    reg = _registry_for(stub, audit, _store(tmp_path))
    await reg.register("default", stub.url, source="seed")
    assert _receipts(reg) == {"default": None}
    await reg.aclose()

    disabled = _registry_for(stub, audit, None)
    await disabled.register("clip", stub.url)
    assert _receipts(disabled) == {"clip": None}
    await disabled.aclose()


@pytest.mark.asyncio
async def test_seed_registration_is_not_persisted(tmp_path: Path, audit):
    """Seeds re-register from config every boot; persisting them would
    resurrect a seed the operator removed from configuration."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("default", stub.url, source="seed")
    assert store.load() == []
    await reg.aclose()


@pytest.mark.asyncio
async def test_grants_are_persisted(tmp_path: Path, audit):
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("gpu_adapter", stub.url)
    reg.grant_permissions("gpu_adapter", ["gpu"], actor="operator")
    assert store.load()[0]["granted_permissions"] == ["gpu"]
    reg.revoke_permissions("gpu_adapter", ["gpu"], actor="operator")
    assert store.load()[0]["granted_permissions"] == []
    await reg.aclose()


@pytest.mark.asyncio
async def test_deregister_removes_receipt(tmp_path: Path, audit):
    """An operator-removed adapter must NOT resurrect on restart."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    reg = _registry_for(stub, audit, store)
    await reg.register("fast_plate_ocr", stub.url)
    await reg.deregister("fast_plate_ocr")
    assert store.load() == []
    # And a fresh registry restoring from the same store sees nothing.
    reg2 = _registry_for(stub, audit, store)
    assert reg2.restore_persisted() == []
    await reg.aclose()
    await reg2.aclose()


# ── Restore across a "restart" ─────────────────────────────────────


@pytest.mark.asyncio
async def test_restart_restores_runtime_adapter_and_grants(tmp_path: Path, audit):
    """The issue-#371 scenario end to end: registrar registered +
    approved fast_plate_ocr; core restarts; the adapter container is
    still up; the new registry must bring it back — approved — without
    any re-registration from outside."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    store = _store(tmp_path)
    reg1 = _registry_for(stub, audit, store)
    await reg1.register("fast_plate_ocr", stub.url)
    reg1.approve_all("fast_plate_ocr", actor="install")
    await reg1.aclose()

    # "Restart": brand-new registry over the same state file.
    reg2 = _registry_for(stub, audit, store)
    assert reg2.get("fast_plate_ocr") is None
    queued = reg2.restore_persisted()
    assert [p.name for p in queued] == ["fast_plate_ocr"]
    await reg2.retry_pending()

    restored = reg2.get("fast_plate_ocr")
    assert restored is not None
    assert restored.source == "runtime"
    assert restored.approval_status == "approved"
    assert restored.is_serving_allowed
    assert reg2.pending_registrations() == []
    await reg2.aclose()


@pytest.mark.asyncio
async def test_restore_never_widens_approval(tmp_path: Path, audit):
    """Sabotage guard for the security property: if the receipt has NO
    grants recorded, restore must land the adapter PENDING even though
    it declares permissions — a restart is not a consent act. (An
    approve-all-on-restore bug would pass the happy-path test above;
    this one catches it.)"""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    store = _store(tmp_path)
    reg1 = _registry_for(stub, audit, store)
    await reg1.register("gpu_adapter", stub.url)   # registered, NOT approved
    await reg1.aclose()

    reg2 = _registry_for(stub, audit, store)
    reg2.restore_persisted()
    await reg2.retry_pending()
    restored = reg2.get("gpu_adapter")
    assert restored is not None
    assert restored.approval_status == "pending"
    assert not restored.is_serving_allowed
    await reg2.aclose()


@pytest.mark.asyncio
async def test_restored_grants_intersect_freshly_declared_keys(tmp_path: Path, audit):
    """The adapter drifted while we were down: it now declares gpu AND
    host_metadata, but only gpu was granted before the restart. gpu must
    restore; host_metadata must stay pending → adapter pending overall."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(gpu=True))
    store = _store(tmp_path)
    reg1 = _registry_for(stub, audit, store)
    await reg1.register("gpu_adapter", stub.url)
    reg1.grant_permissions("gpu_adapter", ["gpu"], actor="operator")
    await reg1.aclose()

    caps = _base_caps(gpu=True)
    caps["permissions"]["host_metadata"] = True
    stub.update_capabilities(caps)

    reg2 = _registry_for(stub, audit, store)
    reg2.restore_persisted()
    await reg2.retry_pending()
    restored = reg2.get("gpu_adapter")
    assert restored is not None
    assert restored.granted_permissions == {"gpu"}
    assert restored.approval_status == "pending"
    await reg2.aclose()


@pytest.mark.asyncio
async def test_seed_name_wins_over_persisted_entry(tmp_path: Path, audit):
    """Configuration beats history: a persisted runtime entry whose name
    collides with an already-registered seed is skipped, not fought over."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    store.save([{"name": "default", "url": "http://old-ghost:1",
                 "granted_permissions": []}])
    reg = _registry_for(stub, audit, store)
    await reg.register("default", stub.url, source="seed")
    assert reg.restore_persisted() == []
    adapter = reg.get("default")
    assert adapter is not None and adapter.url == stub.url
    await reg.aclose()


# ── Deferred registration + retry (the cold-boot race) ─────────────


@pytest.mark.asyncio
async def test_deferred_seed_retries_until_up_with_config_consent(tmp_path: Path, audit):
    """A seed whose container boots after KAI-C used to be 'deferred'
    forever. Now: queued, visible, retried — and once it registers, the
    §8.5 config-as-consent approve-all applies, exactly as if it had
    been up at boot."""
    stub = _DownThenUpStub(url="http://127.0.0.1:9100",
                           capabilities=_base_caps(gpu=True))
    reg = _registry_for(stub, audit, _store(tmp_path))
    reg.defer("default", stub.url, source="seed",
              grant_all_on_register=True, error="boot race")

    await reg.retry_pending()          # still down — stays queued
    pending = reg.pending_registrations()
    assert len(pending) == 1
    assert pending[0]["name"] == "default"
    assert pending[0]["attempts"] == 1
    assert reg.get("default") is None

    stub.bring_up()
    await reg.retry_pending()          # up now — registers + auto-grants
    adapter = reg.get("default")
    assert adapter is not None
    assert adapter.approval_status == "approved"
    assert reg.pending_registrations() == []
    await reg.aclose()


@pytest.mark.asyncio
async def test_pending_retry_failures_reach_the_operator_log(tmp_path: Path, audit, caplog):
    """A persisted adapter whose registration keeps failing (401 after a
    secret rotation, bad capabilities, ...) used to fail at DEBUG only —
    the operator saw plates stop and nothing in the log said why. The
    first failure and every twentieth must be a WARNING naming the
    adapter, the URL, the attempt count and the error; the ones in
    between stay quiet so a down adapter can't flood the log."""
    stub = _DownThenUpStub(url="http://127.0.0.1:9100",
                           capabilities=_base_caps(gpu=True))
    reg = _registry_for(stub, audit, _store(tmp_path))
    reg.defer("fast_plate_ocr", stub.url, source="runtime",
              grant_all_on_register=False, error="boot race")

    caplog.set_level(logging.DEBUG, logger="kai_c.registry")
    for _ in range(40):
        await reg.retry_pending()       # never comes up
    assert reg.pending_registrations()[0]["attempts"] == 40

    warnings = [r for r in caplog.records
                if r.levelno == logging.WARNING and "fast_plate_ocr" in r.getMessage()]
    # attempt 1, 20 and 40 — three warnings, not forty.
    assert len(warnings) == 3, [w.getMessage() for w in warnings]
    first = warnings[0].getMessage()
    assert "after 1 attempt" in first
    assert stub.url in first
    assert "deferred" in first          # points at GET /api/v1/adapters
    assert "after 40 attempt" in warnings[-1].getMessage()
    await reg.aclose()


@pytest.mark.asyncio
async def test_pending_restore_survives_a_second_restart(tmp_path: Path, audit):
    """Restart while the adapter is STILL down: the queued restore must
    keep its receipt (grants included), or a double restart would
    re-open the amnesia hole."""
    stub = _DownThenUpStub(url="http://127.0.0.1:9100",
                           capabilities=_base_caps(gpu=True))
    store = _store(tmp_path)
    reg1 = _registry_for(stub, audit, store)
    stub.bring_up()
    await reg1.register("fast_plate_ocr", stub.url)
    reg1.approve_all("fast_plate_ocr", actor="install")
    await reg1.aclose()

    stub.up = False                     # adapter down across restarts
    reg2 = _registry_for(stub, audit, store)
    reg2.restore_persisted()
    await reg2.retry_pending()          # fails, stays pending
    assert reg2.get("fast_plate_ocr") is None
    # Force a rewrite of the receipt file WHILE the restore is still
    # pending (any other runtime registration does one): the pending
    # entry must survive the rewrite, grants intact. (First sabotage run
    # proved the weaker "file untouched" assertion passes even when
    # pending entries are dropped from _persist_locked.)
    stub.bring_up()
    await reg2.register("other_adapter", stub.url)
    stub.up = False
    receipts = {e["name"]: e for e in store.load()}
    assert set(receipts) == {"fast_plate_ocr", "other_adapter"}
    assert receipts["fast_plate_ocr"]["granted_permissions"] == ["gpu"]
    await reg2.aclose()

    reg3 = _registry_for(stub, audit, store)  # second restart
    reg3.restore_persisted()
    stub.bring_up()
    await reg3.retry_pending()
    restored = reg3.get("fast_plate_ocr")
    assert restored is not None
    assert restored.approval_status == "approved"
    await reg3.aclose()


@pytest.mark.asyncio
async def test_sovereignty_violation_drops_pending_and_receipt(tmp_path: Path, audit):
    """Retrying can never become a way around policy: a pending adapter
    that turns out to declare egress under local_only is audited,
    dropped from the queue, and its receipt removed — not retried
    forever, not registered."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps(egress=["evil.example.com"]))
    store = _store(tmp_path)
    store.save([{"name": "egressy", "url": stub.url,
                 "granted_permissions": []}])
    reg = _registry_for(stub, audit, store)
    reg.restore_persisted()
    await reg.retry_pending()
    assert reg.get("egressy") is None
    assert reg.pending_registrations() == []
    assert store.load() == []
    await reg.aclose()


@pytest.mark.asyncio
async def test_fresh_runtime_register_supersedes_queued_restore(tmp_path: Path, audit):
    """The overlay registrar re-runs while a restore for the same name
    is still queued (both containers came back together): the live
    registration wins and the queue entry is dropped."""
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    store.save([{"name": "fast_plate_ocr", "url": "http://stale-url:9",
                 "granted_permissions": []}])
    reg = _registry_for(stub, audit, store)
    reg.restore_persisted()
    await reg.register("fast_plate_ocr", stub.url)  # registrar beat the retry
    assert reg.pending_registrations() == []
    adapter = reg.get("fast_plate_ocr")
    assert adapter is not None and adapter.url == stub.url
    assert store.load()[0]["url"] == stub.url
    await reg.aclose()


@pytest.mark.asyncio
async def test_poll_loop_drives_the_retry(tmp_path: Path, audit):
    """The retry must be wired into the BACKGROUND poll loop — calling
    retry_pending() from tests proves the method, this proves the loop.
    A pending seed with a down adapter registers within a few fast poll
    cycles once the adapter comes up, with no explicit retry call."""
    stub = _DownThenUpStub(url="http://127.0.0.1:9100",
                           capabilities=_base_caps())
    transport = httpx.MockTransport(stub.respond)
    reg = AdapterRegistry(
        sovereignty_mode="local_only", audit=audit,
        http_client=httpx.AsyncClient(transport=transport),
        poll_interval_seconds=1,
        state_store=_store(tmp_path),
    )
    reg.defer("default", stub.url, source="seed",
              grant_all_on_register=True, error="boot race")
    await reg.start_polling()
    try:
        stub.bring_up()
        import asyncio
        for _ in range(40):            # up to ~4s of 0.1s waits
            await asyncio.sleep(0.1)
            if reg.get("default") is not None:
                break
        assert reg.get("default") is not None, (
            "poll loop never retried the deferred registration")
    finally:
        await reg.aclose()


@pytest.mark.asyncio
async def test_seed_registration_does_not_wipe_pending_receipts(
    tmp_path: Path, audit,
):
    """The real boot order: ``main.py`` runs the ADAPTER_REGISTRY seed
    loop BEFORE ``restore_persisted()``. A seed registration must not
    truncate the receipt file on its way through — the runtime entries
    are still on disk and nothing has read them yet.

    Regression: ``_persist_locked`` serialises only in-memory
    ``source == "runtime"`` adapters, of which there are none that
    early, so the seed's persist wrote ``{"adapters": []}`` over the
    receipts and ``restore_persisted`` then read the file it had just
    emptied. ``ADAPTER_REGISTRY`` always holds at least ``default``, so
    this fired on EVERY boot — silently unregistering fast_plate_ocr and
    404-ing every plate read (the exact #371 symptom the receipt file
    was added to fix).
    """
    stub = _StubAdapter(url="http://127.0.0.1:9100",
                        capabilities=_base_caps())
    store = _store(tmp_path)
    store.save([{"name": "fast_plate_ocr", "url": stub.url,
                 "granted_permissions": []}])

    reg = _registry_for(stub, audit, store)
    # Seed loop first, exactly as the lifespan handler orders it.
    await reg.register("default", stub.url, source="seed")
    assert [e["name"] for e in store.load()] == ["fast_plate_ocr"], (
        "the seed registration truncated the receipt file"
    )

    # …and the restore that follows still finds it.
    queued = reg.restore_persisted()
    assert [p.name for p in queued] == ["fast_plate_ocr"]
    await reg.retry_pending()
    assert reg.get("fast_plate_ocr") is not None
    await reg.aclose()
