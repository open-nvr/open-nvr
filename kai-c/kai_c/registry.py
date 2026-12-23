# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
KAI-C adapter registry.

Per §11 of the contract design, KAI-C polls each registered adapter's
``/capabilities`` and ``/health`` on:

* adapter registration
* every 60s thereafter (configurable)
* on demand via ``POST /api/v1/adapters/refresh``

It maintains an in-memory cache of capabilities + health + the operator's
permission grants, and emits the §11.2 audit events on every drift:

* ``adapter.registered``           — initial registration
* ``adapter.fingerprint_mismatch`` — ``model.fingerprint`` changed between polls
* ``adapter.capability_drift``     — any other capability field changed
* ``adapter.unavailable``          — ≥3 consecutive /health failures
* ``adapter.deregistered``         — operator removed the adapter
* ``adapter.permission_granted``   — operator granted permission keys (§8)
* ``adapter.permission_revoked``   — operator revoked permission keys (§8)
* ``adapter.receipt_unsaved``      — a change could not be written to the
  receipt file, so a restart would undo it; once per change (#941)

Drift behaviour matches §11.3 (with the §8 approval-flow refinement for
permission additions — the adapter stays visible but stops serving):

| Field changed                        | Action                                  |
|--------------------------------------|-----------------------------------------|
| ``adapter.{name,version}``           | de-register (treat as new adapter)      |
| ``model.fingerprint``                | audit, alert, keep serving              |
| ``model.version``                    | audit, keep serving                     |
| ``permissions.*`` add new permission | BLOCKING — back to ``pending``; serving |
|                                      | stops until the operator re-approves    |
| ``permissions.*`` remove permission  | allow, audit                            |
| ``endpoints.*``                      | audit, no action                        |
| ``scheduling.*``                     | apply silently                          |
| ``cost.*``                           | apply, recompute budget                 |
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import os

import httpx

from kai_c.audit import AuditEventType, AuditStore
from kai_c.contract_types import (
    CapabilitiesResponse,
    HealthResponse,
    Permissions,
)
from kai_c.metrics import MetricsRollup, parse_adapter_metrics, proxy_metrics
from kai_c.persistence import RegistryStateStore
from kai_c.sovereignty import (
    SovereigntyViolation,
    adapter_summary_for_audit,
    check_adapter,
)

logger = logging.getLogger(__name__)


DEFAULT_POLL_INTERVAL_SECONDS: int = 60
DEFAULT_HEALTH_TIMEOUT_SECONDS: float = 2.0
DEFAULT_CAPABILITIES_TIMEOUT_SECONDS: float = 5.0
DEFAULT_METRICS_TIMEOUT_SECONDS: float = 2.0
UNAVAILABLE_THRESHOLD: int = 3  # consecutive health failures → unavailable

# Permissions that are "default-safe" — no operator approval required.
# Anything outside this set requires an explicit operator grant (§8).
# Registration is NOT blocked: the adapter registers into a *pending*
# state (stored + polled + visible) but ``proxy_infer`` and the stream
# proxy fail closed until every declared permission key is granted.
# The ``adapter.registered`` audit event carries
# ``requires_operator_approval=true`` so dashboards can surface the
# pending approval.
SAFE_PERMISSIONS: frozenset[str] = frozenset()  # nothing is default-safe; §8 is strict


# ── Permission-key model (§8 / §11 operator-approval flow) ─────────
#
# A permission "key" is a stable string identifying ONE grantable
# scope, derived from the adapter's declared ``Permissions``. The keys
# are the unit the operator grants/revokes, and the unit we compare
# declared-vs-granted to decide whether an adapter is fully approved.
#
#   gpu                              — the coarse GPU-access flag
#   host_metadata                    — the coarse host-metadata flag
#   network_egress:<host>            — one key per declared egress host
#   host_filesystem:<path>           — one key per declared fs path
#   shared_memory_paths:<path>       — one key per declared shm path
#
# An adapter is "fully approved" iff every declared key is present in
# ``granted_permissions``. An adapter that declares NO permissions has
# an empty declared-key set, which is trivially a subset of the empty
# granted set → auto-approved.


def permission_keys(perms: Permissions) -> list[str]:
    """Return the stable permission-key list for a declared
    ``Permissions`` object. Order is deterministic (gpu, host_metadata,
    then the sorted per-host / per-path keys) so callers can rely on a
    stable ordering in API responses and audit events."""
    keys: list[str] = []
    if perms.gpu:
        keys.append("gpu")
    if perms.host_metadata:
        keys.append("host_metadata")
    for host in sorted(set(perms.network_egress)):
        keys.append(f"network_egress:{host}")
    for path in sorted(set(perms.host_filesystem)):
        keys.append(f"host_filesystem:{path}")
    for path in sorted(set(perms.shared_memory_paths)):
        keys.append(f"shared_memory_paths:{path}")
    return keys


def permission_kind(key: str) -> str:
    """The scope family a permission key belongs to — the part before
    the first ``:`` (or the whole key for the flag permissions)."""
    return key.split(":", 1)[0]


def permission_label(key: str) -> str:
    """Human-facing label for a permission key, for the operator UI."""
    kind = permission_kind(key)
    detail = key.split(":", 1)[1] if ":" in key else ""
    if kind == "gpu":
        return "GPU access"
    if kind == "host_metadata":
        return "Host metadata (hostname, OS, hardware inventory)"
    if kind == "network_egress":
        return f"Network egress to {detail}"
    if kind == "host_filesystem":
        return f"Host filesystem access: {detail}"
    if kind == "shared_memory_paths":
        return f"Shared-memory path: {detail}"
    return key


def permission_sovereignty_conflict(key: str, sovereignty_mode: str) -> bool:
    """True when granting this key would conflict with the active
    sovereignty policy — surfaced in the UI so an operator can't
    silently approve a scope the sovereignty layer will refuse anyway.

    Under ``local_only`` any ``network_egress:*`` key is a conflict
    (the adapter is a cloud-proxy; sovereignty refuses it outright).
    ``federated`` / ``cloud_allowed`` impose no per-key conflict here."""
    if sovereignty_mode == "local_only" and permission_kind(key) == "network_egress":
        return True
    return False


# ── Drift comparison helpers ───────────────────────────────────────


def _permissions_added(old: Permissions, new: Permissions) -> list[str]:
    """Return permission deltas that ADD new scope (the §11.3
    "blocking change" set)."""
    additions: list[str] = []
    if new.gpu and not old.gpu:
        additions.append("gpu")
    new_egress = set(new.network_egress) - set(old.network_egress)
    if new_egress:
        additions.append(f"network_egress+={sorted(new_egress)}")
    new_fs = set(new.host_filesystem) - set(old.host_filesystem)
    if new_fs:
        additions.append(f"host_filesystem+={sorted(new_fs)}")
    new_shm = set(new.shared_memory_paths) - set(old.shared_memory_paths)
    if new_shm:
        additions.append(f"shared_memory_paths+={sorted(new_shm)}")
    if new.host_metadata and not old.host_metadata:
        additions.append("host_metadata")
    return additions


def _capabilities_diff(
    old: CapabilitiesResponse, new: CapabilitiesResponse
) -> dict[str, Any]:
    """Compute a high-level diff between two capability snapshots —
    used for the audit ``adapter.capability_drift`` event."""
    diff: dict[str, Any] = {}
    if old.adapter.name != new.adapter.name:
        diff["adapter.name"] = [old.adapter.name, new.adapter.name]
    if old.adapter.version != new.adapter.version:
        diff["adapter.version"] = [old.adapter.version, new.adapter.version]
    if old.model.version != new.model.version:
        diff["model.version"] = [old.model.version, new.model.version]
    if old.tasks_advertised != new.tasks_advertised:
        diff["tasks_advertised"] = [
            list(old.tasks_advertised),
            list(new.tasks_advertised),
        ]
    if [c.model_dump() for c in old.capabilities] != [c.model_dump() for c in new.capabilities]:
        # v1.1 descriptors are self-descriptive metadata — benign drift,
        # but it belongs in the audit trail like any other change.
        diff["capabilities"] = "changed"
    if old.endpoints.model_dump() != new.endpoints.model_dump():
        diff["endpoints"] = "changed"
    return diff


#: How long the proxy waits for one adapter answer. A caption on a CPU
#: vision model can take a minute; the hard-coded 30 s this replaced cut
#: every such call off, the caller read the 502 as a plain failure rather
#: than a timeout, and asked again — the box computed captions nobody
#: ever saved (Ventuno Q, 2026-11-05). Core's own enrichment timeout is
#: 90 s by default; this default matches it so core, not the proxy, is the
#: one that decides.
DEFAULT_INFER_TIMEOUT_SECONDS = 90.0


def infer_timeout_s() -> float:
    raw = os.environ.get("KAI_C_INFER_TIMEOUT_S", "").strip()
    try:
        return max(1.0, float(raw)) if raw else DEFAULT_INFER_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_INFER_TIMEOUT_SECONDS


class AdapterTimeout(Exception):
    """The adapter accepted the call and did not answer in time: a 504 to
    the caller, which counts it as a timeout (its breaker), not as the
    adapter being unreachable."""


# ── Registry state ─────────────────────────────────────────────────


@dataclass
class RegisteredAdapter:
    """Per-adapter cache. Capabilities + health + permission grants
    + consecutive-failure counter for the unavailable threshold."""

    name: str
    url: str
    capabilities: CapabilitiesResponse
    fingerprint: str | None
    health: HealthResponse | None = None
    last_polled: float = 0.0
    consecutive_health_failures: int = 0
    granted_permissions: set[str] = field(default_factory=set)
    #: "runtime" — registered via the API (an app overlay's registrar,
    #: an operator) and therefore PERSISTED across restarts (#371);
    #: "seed" — from ADAPTER_REGISTRY configuration, re-registered from
    #: env on every boot and never persisted (a seed removed from
    #: config must not resurrect from disk).
    source: str = "runtime"

    def declared_keys(self) -> list[str]:
        """The permission keys this adapter declares in /capabilities."""
        return permission_keys(self.capabilities.permissions)

    def pending_keys(self) -> list[str]:
        """Declared keys that have NOT yet been granted by an operator."""
        granted = self.granted_permissions
        return [k for k in self.declared_keys() if k not in granted]

    @property
    def approval_status(self) -> str:
        """``"approved"`` iff every declared key is granted (an adapter
        that declares no permission is trivially approved); otherwise
        ``"pending"``. Derived — never stored — so it can't drift out of
        sync with ``granted_permissions``."""
        return "approved" if not self.pending_keys() else "pending"

    @property
    def is_serving_allowed(self) -> bool:
        """Fail-closed serving gate: only a fully-approved adapter may
        serve inference (§8 / §11)."""
        return self.approval_status == "approved"


@dataclass
class PendingRegistration:
    """An adapter we KNOW should exist but could not (yet) register —
    a seed whose container was still booting, or a persisted runtime
    adapter that was unreachable during restore. The poll loop retries
    these every cycle until they register or hit a policy violation
    (#371 — before this, a failed registration was permanent silence).

    ``grant_all_on_register`` carries the §8.5 config-as-consent
    semantics for seeds: their declared keys are granted on successful
    (re-)registration, exactly as the startup seed loop would have.
    Restored runtime adapters instead re-apply ``granted_keys`` — the
    operator's actual recorded decisions — through the normal grant
    path, so capability drift while we were down still lands the
    adapter in ``pending`` for any newly-declared key."""

    name: str
    url: str
    source: str  # "seed" | "runtime"
    grant_all_on_register: bool = False
    granted_keys: tuple[str, ...] = ()
    last_error: str = ""
    attempts: int = 0


# ── Async HTTP helpers ─────────────────────────────────────────────


async def fetch_capabilities(client: httpx.AsyncClient, url: str) -> CapabilitiesResponse:
    """Fetch + validate /capabilities. Raises on any failure."""
    response = await client.get(f"{url.rstrip('/')}/capabilities", timeout=DEFAULT_CAPABILITIES_TIMEOUT_SECONDS)
    response.raise_for_status()
    return CapabilitiesResponse.model_validate(response.json())


async def fetch_health(client: httpx.AsyncClient, url: str) -> HealthResponse:
    """Fetch + validate /health. Raises on any failure."""
    response = await client.get(f"{url.rstrip('/')}/health", timeout=DEFAULT_HEALTH_TIMEOUT_SECONDS)
    response.raise_for_status()
    return HealthResponse.model_validate(response.json())


async def fetch_metrics_text(client: httpx.AsyncClient, url: str) -> str:
    """Fetch the adapter's Prometheus /metrics exposition text.
    Raises on any failure — callers treat metrics as best-effort."""
    response = await client.get(f"{url.rstrip('/')}/metrics", timeout=DEFAULT_METRICS_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.text


# ── Registry ───────────────────────────────────────────────────────


class AdapterRegistry:
    """In-memory adapter registry with background polling.

    Lifecycle:
      1. ``await registry.register(name, url)`` polls /capabilities,
         runs sovereignty + permission checks, stores. Emits
         ``adapter.registered``.
      2. ``await registry.refresh(name)`` re-polls /capabilities +
         /health for a single adapter; emits drift events as needed.
      3. ``await registry.start_polling()`` kicks off a background
         task that calls ``refresh`` for every adapter every
         ``poll_interval_seconds``.
      4. ``await registry.deregister(name)`` removes, emits
         ``adapter.deregistered``.

    All operations are async because httpx + asyncio is the natural
    fit for KAI-C's FastAPI host. The internal state dict is guarded
    by a threading.Lock so synchronous lookups (e.g., from the /infer
    handler) are safe to call without the async loop.
    """

    def __init__(
        self,
        *,
        sovereignty_mode: str,
        audit: AuditStore,
        poll_interval_seconds: int = DEFAULT_POLL_INTERVAL_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        auth_token: str | None = None,
        state_store: RegistryStateStore | None = None,
    ) -> None:
        self._sovereignty_mode = sovereignty_mode.lower()
        self._audit = audit
        self._poll_interval = poll_interval_seconds
        self._adapters: dict[str, RegisteredAdapter] = {}
        # #371: durable receipts for runtime registrations + the retry
        # queue for adapters that SHOULD register but couldn't yet.
        self._state_store = state_store or RegistryStateStore(None)
        self._pending: dict[str, PendingRegistration] = {}
        # Read the receipts NOW, at construction, not in
        # ``restore_persisted``. The lifespan handler runs the
        # ADAPTER_REGISTRY seed loop first, and every registration
        # persists — so by the time restore runs, the file has already
        # been rewritten from a registry that holds no runtime adapters
        # yet. Snapshotting here (plus the ``_restored`` carry-over in
        # ``_persist_locked``) makes those writes lossless.
        self._boot_receipts: list[dict[str, Any]] = self._state_store.load()
        # What the receipt file holds, by adapter name: the last write
        # that succeeded. An adapter whose receipt differs from this is
        # reported as "unsaved" (#941).
        self._saved_receipts: dict[str, dict[str, Any]] = {
            r["name"]: r for r in self._boot_receipts
        }
        # The names whose entry in the file is out of date, with the
        # entry each should have (``None``: it should be gone). Kept so
        # a failed write is audited once per change, not once per
        # adapter on every later failed write.
        self._unsaved: dict[str, dict[str, Any] | None] = {}
        self._restored = False
        self._lock = threading.Lock()
        # §05 observability — bounded per-adapter rollups fed by the
        # /metrics scrape on the same 60s poll (see refresh()).
        self._metrics = MetricsRollup()
        # ``trust_env=False`` so HTTP_PROXY etc. don't redirect our
        # adapter probes through some operator-side proxy (same logic
        # as the conformance kit).
        #
        # ``auth_token`` is attached as ``Authorization: Bearer`` on every
        # probe. Without it, /capabilities + /hardware/evaluation polls
        # succeed only during the adapter's 5-minute registration grace
        # window and then 401 forever (the SDK enforces the token once the
        # window closes). The /infer path already sends this same token.
        self._owns_client = http_client is None
        if http_client is not None:
            self._client: httpx.AsyncClient = http_client
        else:
            headers = (
                {"Authorization": f"Bearer {auth_token}"} if auth_token else None
            )
            self._client = httpx.AsyncClient(trust_env=False, headers=headers)
        self._poll_task: asyncio.Task | None = None
        self._stop_flag = asyncio.Event()

    @property
    def sovereignty_mode(self) -> str:
        return self._sovereignty_mode

    @property
    def metrics(self) -> MetricsRollup:
        """The §05 per-adapter metrics rollup store."""
        return self._metrics

    async def aclose(self) -> None:
        await self.stop_polling()
        if self._owns_client:
            await self._client.aclose()

    # ── Public API ─────────────────────────────────────────────────

    async def register(
        self, name: str, url: str, *, source: str = "runtime"
    ) -> RegisteredAdapter:
        """Register an adapter. Polls /capabilities, runs sovereignty,
        stores. Raises ``SovereigntyViolation`` on policy failure,
        ``httpx.HTTPError`` on adapter unreachability.

        ``source="runtime"`` registrations are persisted so they
        survive a KAI-C restart (#371); ``source="seed"`` ones come
        from ADAPTER_REGISTRY configuration and are not."""
        url = url.rstrip("/")

        # URL-only sovereignty check (no capabilities yet for the
        # network_egress check — but we want to fail fast on bad URLs).
        check_adapter(
            sovereignty_mode=self._sovereignty_mode,
            adapter_url=url,
            capabilities=None,
        )

        caps = await fetch_capabilities(self._client, url)

        # Now the full check including egress.
        check_adapter(
            sovereignty_mode=self._sovereignty_mode,
            adapter_url=url,
            capabilities=caps,
        )

        adapter = RegisteredAdapter(
            name=name,
            url=url,
            capabilities=caps,
            fingerprint=caps.model.fingerprint,
            source=source,
        )
        # §8 / §11 approval gate: do NOT auto-grant. An adapter that
        # declares any permission starts with an EMPTY granted set →
        # approval_status "pending" → it is stored + visible but MUST
        # NOT serve inference until an operator grants. An adapter that
        # declares no permission is trivially approved (∅ ⊆ ∅).
        #
        # The one exception is consent the operator ALREADY gave this
        # adapter at this URL — still registered, queued for a restore,
        # or in a receipt not restored yet. Re-registering is not a
        # reason to forget it: after a host boot the app that owns an
        # adapter often re-registers it before KAI-C's first restore
        # retry reaches the (slower-booting) adapter container, and
        # dropping the queued restore here silently put the adapter
        # back to "pending" on every reboot. It is re-applied below
        # through grant_permissions, i.e. audited and intersected with
        # what the adapter declares NOW, so new scope still waits.
        with self._lock:
            remembered = self._remembered_grants_locked(name, url, source)
            self._adapters[name] = adapter
            # A successful registration supersedes any queued retry for
            # the same name (a restore raced a fresh runtime register).
            self._pending.pop(name, None)
            self._persist_locked()

        # §11.2 audit — adapter.registered
        self._audit.emit(
            AuditEventType.ADAPTER_REGISTERED,
            adapter=name,
            registration_url=url,
            adapter_version=caps.adapter.version,
            model_name=caps.model.name,
            model_version=caps.model.version,
            model_fingerprint=caps.model.fingerprint,
            declared_permissions=caps.permissions.model_dump(mode="json"),
            declared_permission_keys=adapter.declared_keys(),
            approval_status=adapter.approval_status,
            contract_version=caps.adapter.supported_contract_versions,
            requires_operator_approval=self._requires_approval(caps.permissions),
        )
        logger.info(
            "adapter registered: %s @ %s (approval_status=%s)",
            name, url, adapter.approval_status,
        )
        if remembered:
            adapter, _ = self.grant_permissions(
                name, sorted(remembered), actor="system:state-restore"
            )
        return adapter

    def _remembered_grants_locked(self, name: str, url: str, source: str) -> set[str]:
        """The keys an operator already granted ``name`` at ``url``: from
        the adapter as registered now, a queued restore, or a receipt
        read at boot and not restored yet. MUST be called with
        ``self._lock`` held. Runtime registrations only (a seed's
        consent is its configuration, re-applied by the seed loop), and
        the same URL only: a name re-pointed elsewhere is a different
        adapter and needs fresh consent."""
        if source != "runtime":
            return set()
        found: set[str] = set()
        current = self._adapters.get(name)
        if current is not None and current.url == url:
            found |= current.granted_permissions
        queued = self._pending.get(name)
        if queued is not None and queued.source == "runtime" and queued.url == url:
            found |= set(queued.granted_keys)
        if not self._restored:
            for receipt in self._boot_receipts:
                if receipt.get("name") == name and str(receipt.get("url") or "").rstrip("/") == url:
                    found |= set(receipt.get("granted_permissions") or [])
        return found

    async def deregister(self, name: str, *, reason: str = "operator_action") -> None:
        with self._lock:
            adapter = self._adapters.pop(name, None)
            # An explicit removal also cancels any queued retry and
            # drops the persisted receipt — a deregistered adapter must
            # not resurrect on the next restart.
            self._pending.pop(name, None)
            self._persist_locked()
        if adapter is None:
            return
        # Drop the metrics series so the rollup store stays bounded by
        # the number of LIVE adapters.
        self._metrics.forget(name)
        self._audit.emit(
            AuditEventType.ADAPTER_DEREGISTERED,
            adapter=name,
            reason=reason,
        )
        logger.info("adapter deregistered: %s reason=%s", name, reason)

    async def refresh(self, name: str) -> None:
        """Re-poll /capabilities + /health for one adapter; emit drift
        events as appropriate."""
        with self._lock:
            adapter = self._adapters.get(name)
        if adapter is None:
            return

        # Health probe — failures bump the unavailable counter; we do
        # NOT de-register on health flakiness alone.
        try:
            health = await fetch_health(self._client, adapter.url)
            adapter.health = health
            adapter.consecutive_health_failures = 0
        except Exception as exc:
            adapter.consecutive_health_failures += 1
            if adapter.consecutive_health_failures == UNAVAILABLE_THRESHOLD:
                self._audit.emit(
                    AuditEventType.ADAPTER_UNAVAILABLE,
                    adapter=name,
                    reason=str(exc),
                    consecutive_failures=adapter.consecutive_health_failures,
                )

        # Metrics scrape (§05) — same poll, best-effort. A missing or
        # broken /metrics endpoint never disturbs the health/drift
        # story; the rollup simply gets no sample this cycle.
        try:
            metrics_text = await fetch_metrics_text(self._client, adapter.url)
            self._metrics.record_sample(name, parse_adapter_metrics(metrics_text))
        except Exception as exc:
            logger.debug("metrics poll failed for %s: %s", name, exc)

        # Capabilities probe — drift detection vs. cached snapshot.
        try:
            new_caps = await fetch_capabilities(self._client, adapter.url)
        except Exception as exc:
            logger.warning("capabilities poll failed for %s: %s", name, exc)
            adapter.last_polled = time.time()
            return

        old_caps = adapter.capabilities

        # Sovereignty check on the FRESH capabilities. An adapter that
        # adds network_egress at runtime in local_only mode gets
        # de-registered.
        try:
            check_adapter(
                sovereignty_mode=self._sovereignty_mode,
                adapter_url=adapter.url,
                capabilities=new_caps,
            )
        except SovereigntyViolation as exc:
            self._audit.emit(
                AuditEventType.INFERENCE_REFUSED_SOVEREIGNTY,
                adapter=name,
                reason=str(exc),
                sovereignty_mode=self._sovereignty_mode,
                **adapter_summary_for_audit(new_caps),
            )
            await self.deregister(name, reason="sovereignty_violation_on_refresh")
            return

        # Fingerprint mismatch (§11.3 — audit + keep serving).
        if (
            new_caps.model.fingerprint
            and adapter.fingerprint
            and new_caps.model.fingerprint != adapter.fingerprint
        ):
            self._audit.emit(
                AuditEventType.ADAPTER_FINGERPRINT_MISMATCH,
                adapter=name,
                previous_fingerprint=adapter.fingerprint,
                current_fingerprint=new_caps.model.fingerprint,
            )
            # §05 — the drift timeline in the metrics rollup ("the
            # weights changed under you", per the decision view).
            self._metrics.record_fingerprint_change(name)
            adapter.fingerprint = new_caps.model.fingerprint

        # Permissions ADDED — §11.3 blocking change. Rather than making
        # the adapter VANISH (the old behaviour de-registered it), we
        # KEEP it but move it back to ``pending`` so the operator UI can
        # show "new permission requested, re-approve" (§8 / §11 intent).
        # Concretely: apply the fresh capabilities, then drop any granted
        # key that is no longer declared or was newly added, so
        # approval_status re-derives to "pending" and serving stops until
        # the operator re-grants.
        added = _permissions_added(old_caps.permissions, new_caps.permissions)
        if added:
            with self._lock:
                # Re-derive granted against the NEW declared set: keep
                # only keys that were both already granted AND still in
                # the OLD declared set (i.e. not newly-added scope). Any
                # newly-added key is left ungranted → pending.
                new_declared = set(permission_keys(new_caps.permissions))
                old_declared = set(permission_keys(old_caps.permissions))
                previously_granted = adapter.granted_permissions
                adapter.granted_permissions = {
                    k
                    for k in previously_granted
                    if k in new_declared and k in old_declared
                }
                adapter.capabilities = new_caps
                status = adapter.approval_status
                self._persist_locked()
            self._audit.emit(
                AuditEventType.ADAPTER_CAPABILITY_DRIFT,
                adapter=name,
                field_path="permissions",
                action_taken="moved to pending (re-approval required)",
                added_permissions=added,
                approval_status=status,
            )
            adapter.last_polled = time.time()
            return

        # Other drift — audit, keep serving.
        diff = _capabilities_diff(old_caps, new_caps)
        if diff:
            self._audit.emit(
                AuditEventType.ADAPTER_CAPABILITY_DRIFT,
                adapter=name,
                diff=diff,
                action_taken="audited",
            )

        # Apply the new snapshot. §11.3: permission REMOVALS are allowed
        # (scope narrowed) — but any grant for a key the adapter no
        # longer declares must be dropped, otherwise a later re-add of
        # the same key would silently inherit the old grant instead of
        # going back through operator approval. The system revocation is
        # audited like an operator one ("operator or system revokes").
        with self._lock:
            adapter.capabilities = new_caps
            stale_grants = sorted(
                adapter.granted_permissions - set(permission_keys(new_caps.permissions))
            )
            adapter.granted_permissions.difference_update(stale_grants)
            status_after = adapter.approval_status
            if stale_grants:
                self._persist_locked()
        if stale_grants:
            self._emit_grant_event(
                AuditEventType.ADAPTER_PERMISSION_REVOKED,
                adapter=name,
                keys=stale_grants,
                actor="system:permission_no_longer_declared",
                approval_status=status_after,
            )
        adapter.last_polled = time.time()

    # ── Permission grants (§8 / §11 operator-approval flow) ─────────

    def _emit_grant_event(
        self,
        event_type: AuditEventType,
        *,
        adapter: str,
        keys: list[str],
        actor: str,
        approval_status: str,
    ) -> str:
        """Emit a grant/revoke audit event with a fresh
        ``adapter_grant_id`` (uuid) capturing {adapter, keys, actor, ts}.
        Returns the grant_id so the HTTP layer can echo it back and the
        server-side audit log can cross-reference it."""
        grant_id = uuid.uuid4().hex
        self._audit.emit(
            event_type,
            adapter=adapter,
            adapter_grant_id=grant_id,
            keys=keys,
            actor=actor,
            approval_status=approval_status,
        )
        return grant_id

    def grant_permissions(
        self, name: str, keys: list[str], actor: str
    ) -> tuple[RegisteredAdapter, str]:
        """Grant one or more declared permission keys for an adapter.

        Only DECLARED keys can be granted — granting a key the adapter
        never asked for is a no-op for that key (it can never affect
        approval_status, since approval compares against declared keys).
        Recomputes approval_status (derived) and emits
        ``adapter.permission_granted`` with an ``adapter_grant_id``.
        Returns ``(adapter, grant_id)``. Thread-safe. Raises ``KeyError``
        for an unknown adapter."""
        with self._lock:
            adapter = self._adapters.get(name)
            if adapter is None:
                raise KeyError(name)
            declared = set(adapter.declared_keys())
            granted_now = sorted(set(keys) & declared)
            adapter.granted_permissions.update(granted_now)
            status = adapter.approval_status
            self._persist_locked()
        grant_id = self._emit_grant_event(
            AuditEventType.ADAPTER_PERMISSION_GRANTED,
            adapter=name,
            keys=granted_now,
            actor=actor,
            approval_status=status,
        )
        logger.info(
            "adapter %s: granted %s by %s (approval_status=%s)",
            name, granted_now, actor, status,
        )
        return adapter, grant_id

    def revoke_permissions(
        self, name: str, keys: list[str], actor: str
    ) -> tuple[RegisteredAdapter, str]:
        """Revoke one or more previously-granted permission keys.

        Revoking any declared key that was granted flips the adapter
        back to ``pending`` (which immediately stops it serving, since
        serving is gated on approval_status). Recomputes approval_status
        and emits ``adapter.permission_revoked`` with an
        ``adapter_grant_id``. Returns ``(adapter, grant_id)``.
        Thread-safe. Raises ``KeyError`` for an unknown adapter."""
        with self._lock:
            adapter = self._adapters.get(name)
            if adapter is None:
                raise KeyError(name)
            revoked_now = sorted(set(keys) & adapter.granted_permissions)
            adapter.granted_permissions.difference_update(revoked_now)
            status = adapter.approval_status
            self._persist_locked()
        grant_id = self._emit_grant_event(
            AuditEventType.ADAPTER_PERMISSION_REVOKED,
            adapter=name,
            keys=revoked_now,
            actor=actor,
            approval_status=status,
        )
        logger.info(
            "adapter %s: revoked %s by %s (approval_status=%s)",
            name, revoked_now, actor, status,
        )
        return adapter, grant_id

    def approve_all(self, name: str, actor: str) -> tuple[RegisteredAdapter, str]:
        """Grant every currently-declared permission key in one action
        — the operator-UI "approve" button. Emits
        ``adapter.permission_granted`` with an ``adapter_grant_id``
        capturing the full declared-key set. Returns
        ``(adapter, grant_id)``. Thread-safe. Raises ``KeyError`` for an
        unknown adapter."""
        with self._lock:
            adapter = self._adapters.get(name)
            if adapter is None:
                raise KeyError(name)
            declared = adapter.declared_keys()
            adapter.granted_permissions.update(declared)
            status = adapter.approval_status
            self._persist_locked()
        grant_id = self._emit_grant_event(
            AuditEventType.ADAPTER_PERMISSION_GRANTED,
            adapter=name,
            keys=declared,
            actor=actor,
            approval_status=status,
        )
        logger.info(
            "adapter %s: approve-all (%s keys) by %s (approval_status=%s)",
            name, len(declared), actor, status,
        )
        return adapter, grant_id

    # ── #371: persistence + deferred-registration retry ─────────────

    def _persist_locked(self) -> None:
        """Write the runtime-adapter receipts. MUST be called with
        ``self._lock`` held (every caller already is — this is the
        one-liner they share). Best-effort: the store logs and swallows
        I/O failures, so a full disk can't take down a grant call. A
        failed write is audited for each adapter whose receipt on disk
        it leaves out of date, once per change (#941)."""
        if not self._state_store.enabled:
            return
        entries = [
            self._receipt_for(a)
            for a in self._adapters.values()
            if a.source == "runtime"
        ]
        # Runtime adapters queued for a restore retry keep their receipt
        # too — a second restart while the adapter is still down must
        # not forget it (that would re-open the exact hole this fixes).
        for p in self._pending.values():
            if p.source == "runtime" and p.name not in self._adapters:
                entries.append({
                    "name": p.name,
                    "url": p.url,
                    "granted_permissions": sorted(p.granted_keys),
                })
        # Receipts read at construction that ``restore_persisted`` has
        # not consumed yet are still ours to keep. Without this, the
        # first seed registration of the boot — ADAPTER_REGISTRY always
        # holds at least ``default`` — serialises an EMPTY runtime set
        # over the file, and the restore that follows reads back the
        # receipts it just destroyed. That silently unregistered
        # fast_plate_ocr on every restart: the exact #371 hole this
        # file exists to close. A name a seed has since claimed is
        # dropped on purpose — configuration beats history.
        if not self._restored:
            known = {e["name"] for e in entries}
            for receipt in self._boot_receipts:
                if receipt["name"] in known or receipt["name"] in self._adapters:
                    continue
                entries.append(dict(receipt))
        entries.sort(key=lambda e: e["name"])
        error = self._state_store.save(entries)
        receipts = {e["name"]: e for e in entries}
        if error is None:
            self._saved_receipts = receipts
            self._unsaved = {}
            return
        unsaved: dict[str, dict[str, Any] | None] = {}
        for name in sorted(receipts.keys() | self._saved_receipts.keys()):
            wanted = receipts.get(name)
            on_disk = self._saved_receipts.get(name)
            if wanted == on_disk:
                continue
            # A stale receipt under a name a seed holds now loses
            # nothing: the seed registers from configuration at every
            # boot and wins over the file. Not worth an alarm.
            if wanted is None and (name in self._adapters or name in self._pending):
                continue
            unsaved[name] = wanted
            if name in self._unsaved and self._unsaved[name] == wanted:
                continue  # already reported, and nothing changed since
            self._audit.emit(
                AuditEventType.ADAPTER_RECEIPT_UNSAVED,
                adapter=name,
                change=self._receipt_change(wanted, on_disk),
                path=str(self._state_store.path),
                error=error,
            )
        self._unsaved = unsaved

    @staticmethod
    def _receipt_change(
        wanted: dict[str, Any] | None, on_disk: dict[str, Any] | None
    ) -> str:
        """What a restart would undo: ``"added"`` (the adapter would be
        forgotten), ``"removed"`` (it would come back) or ``"changed"``
        (it would come back with its old address or grants)."""
        if on_disk is None:
            return "added"
        return "removed" if wanted is None else "changed"

    @staticmethod
    def _receipt_for(adapter: RegisteredAdapter) -> dict[str, Any]:
        """The receipt-file entry for a registered adapter."""
        return {
            "name": adapter.name,
            "url": adapter.url,
            "granted_permissions": sorted(adapter.granted_permissions),
        }

    def _receipt_status_locked(self, adapter: RegisteredAdapter) -> str | None:
        """``"saved"`` when the receipt file holds this adapter as it is
        registered now, ``"unsaved"`` when the last write failed and a
        restart would lose it (#941). ``None`` when no receipt is kept:
        a seed, or persistence disabled. MUST be called with
        ``self._lock`` held."""
        if adapter.source != "runtime" or not self._state_store.enabled:
            return None
        saved = self._saved_receipts.get(adapter.name)
        return "saved" if saved == self._receipt_for(adapter) else "unsaved"

    def unsaved_receipts(self) -> list[dict[str, str]]:
        """Every name whose entry in the receipt file is out of date
        after a failed write, with what a restart would undo (see
        ``_receipt_change``). This is the only place a removal that did
        not reach the disk shows: the adapter has left the listing, and
        a restart would bring it back (#941). Empty when the file is up
        to date."""
        with self._lock:
            return [
                {
                    "name": name,
                    "change": self._receipt_change(
                        wanted, self._saved_receipts.get(name)
                    ),
                }
                for name, wanted in sorted(self._unsaved.items())
            ]

    def defer(
        self,
        name: str,
        url: str,
        *,
        source: str,
        grant_all_on_register: bool = False,
        granted_keys: list[str] | None = None,
        error: str = "",
    ) -> None:
        """Queue an adapter the registry should keep trying to register
        — a seed whose container is still booting, or a persisted
        runtime adapter that was unreachable at restore. Retried every
        poll cycle by ``retry_pending``."""
        with self._lock:
            if name in self._adapters:
                return
            self._pending[name] = PendingRegistration(
                name=name,
                url=url.rstrip("/"),
                source=source,
                grant_all_on_register=grant_all_on_register,
                granted_keys=tuple(sorted(granted_keys or [])),
                last_error=error,
            )
            if source == "runtime":
                self._persist_locked()
        logger.info(
            "adapter %s @ %s queued for registration retry (%s)",
            name, url, error or "unreachable",
        )

    def pending_registrations(self) -> list[dict[str, Any]]:
        """The adapters we know about but could not register — surfaced
        additively on GET /api/v1/adapters so a missing adapter is a
        visible row, not silence (#371)."""
        with self._lock:
            return [
                {
                    "name": p.name,
                    "url": p.url,
                    "source": p.source,
                    "attempts": p.attempts,
                    "last_error": p.last_error,
                    "receipt": self._pending_receipt_status_locked(p),
                }
                for p in self._pending.values()
            ]

    def _pending_receipt_status_locked(self, p: PendingRegistration) -> str | None:
        """``_receipt_status_locked`` for an adapter still waiting to
        register. MUST be called with ``self._lock`` held."""
        if p.source != "runtime" or not self._state_store.enabled:
            return None
        wanted = {
            "name": p.name,
            "url": p.url,
            "granted_permissions": sorted(p.granted_keys),
        }
        return "saved" if self._saved_receipts.get(p.name) == wanted else "unsaved"

    def restore_persisted(self) -> list[PendingRegistration]:
        """Load the receipt file and queue every persisted runtime
        adapter for registration. Called once from the lifespan handler
        AFTER config seeds (a name colliding with a seed defers to the
        seed — configuration wins over history). Returns what was
        queued, for the boot log. Actual registration happens on the
        first ``retry_pending`` pass, so an unreachable adapter can
        never slow down boot.

        Reads the snapshot taken at construction, not the file: the
        seed loop that ran first has already rewritten it."""
        queued: list[PendingRegistration] = []
        for entry in self._boot_receipts:
            name = entry["name"]
            with self._lock:
                if name in self._adapters or name in self._pending:
                    continue
                pending = PendingRegistration(
                    name=name,
                    url=entry["url"],
                    source="runtime",
                    granted_keys=tuple(entry["granted_permissions"]),
                    last_error="restore pending",
                )
                self._pending[name] = pending
            queued.append(pending)
        if queued:
            logger.info(
                "restoring %d persisted adapter registration(s): %s",
                len(queued), ", ".join(p.name for p in queued),
            )
        # The snapshot has been consumed — every entry worth keeping is
        # now in ``_pending``. Flip the flag and write once, so a
        # receipt a seed claimed (or one that was never restorable)
        # leaves the file instead of lingering forever.
        with self._lock:
            self._restored = True
            self._persist_locked()
        return queued

    async def retry_pending(self) -> None:
        """Try to register everything in the pending queue. Runs on
        every poll cycle (and once right after restore). Transient
        failures stay queued; a sovereignty violation is audited and
        dropped — policy won't fix itself by retrying."""
        with self._lock:
            batch = list(self._pending.values())
        for p in batch:
            try:
                await self.register(p.name, p.url, source=p.source)
            except SovereigntyViolation as exc:
                self._audit.emit(
                    AuditEventType.INFERENCE_REFUSED_SOVEREIGNTY,
                    adapter=p.name,
                    reason=str(exc),
                    sovereignty_mode=self._sovereignty_mode,
                    registration_url=p.url,
                )
                logger.warning(
                    "dropping pending adapter %s: sovereignty refused (%s)",
                    p.name, exc,
                )
                with self._lock:
                    self._pending.pop(p.name, None)
                    if p.source == "runtime":
                        self._persist_locked()
                continue
            except Exception as exc:  # unreachable / bad capabilities
                with self._lock:
                    current = self._pending.get(p.name)
                    if current is not None:
                        current.attempts += 1
                        current.last_error = str(exc)
                    attempts = current.attempts if current is not None else 0
                # WARNING on the first failure and every twentieth after,
                # not DEBUG on all of them. A persisted adapter whose
                # registration keeps failing is the thing an operator most
                # needs to hear about — the plate reader that answered 401
                # for an hour after a secret changed was invisible in the
                # logs precisely because this line was DEBUG, and it took
                # a manual poll of KAI-C to find out why plates stopped.
                if attempts == 1 or attempts % 20 == 0:
                    logger.warning(
                        "adapter %s is still not registered after %d "
                        "attempt(s) — %s (url %s). It stays queued and is "
                        "retried every poll; see the `deferred` list on "
                        "GET /api/v1/adapters.",
                        p.name, attempts, exc, p.url,
                    )
                else:
                    logger.debug(
                        "registration retry failed for %s @ %s: %s",
                        p.name, p.url, exc,
                    )
                continue
            # Registered. Re-apply the recorded consent through the
            # NORMAL grant paths (audited, drift-safe): seeds get the
            # §8.5 config-as-consent approve-all; restored runtime
            # adapters got exactly the keys the operator had granted —
            # intersected against today's declared set, so new scope
            # stays pending — inside register() itself, which is also
            # what keeps them when someone else registers the adapter
            # first (see _remembered_grants_locked).
            if p.grant_all_on_register:
                self.approve_all(p.name, actor="system:startup-config")
            logger.info(
                "pending adapter %s registered after %d retry attempt(s)",
                p.name, p.attempts,
            )

    def permissions_view(self, name: str) -> dict[str, Any] | None:
        """The §11 permission view for one adapter — declared keys with
        labels/kind/sovereignty-conflict flags, granted keys, pending
        keys, and the derived approval_status. Returns ``None`` for an
        unknown adapter so the HTTP layer can map that to a 404."""
        with self._lock:
            adapter = self._adapters.get(name)
            if adapter is None:
                return None
            granted = sorted(adapter.granted_permissions)
            declared = [
                {
                    "key": key,
                    "label": permission_label(key),
                    "kind": permission_kind(key),
                    "sovereignty_conflict": permission_sovereignty_conflict(
                        key, self._sovereignty_mode
                    ),
                }
                for key in adapter.declared_keys()
            ]
            return {
                "adapter": name,
                "approval_status": adapter.approval_status,
                "declared": declared,
                "granted": granted,
                "pending": adapter.pending_keys(),
                "receipt": self._receipt_status_locked(adapter),
            }

    # ── Synchronous lookups (safe to call from the /infer handler) ──

    def get(self, name: str) -> RegisteredAdapter | None:
        with self._lock:
            return self._adapters.get(name)

    def list_names(self) -> list[str]:
        with self._lock:
            return sorted(self._adapters.keys())

    def list_summaries(self) -> list[dict[str, Any]]:
        """Lightweight summary for the /api/v1/adapters listing."""
        with self._lock:
            return [
                {
                    "name": a.name,
                    "url": a.url,
                    "adapter_name": a.capabilities.adapter.name,
                    "adapter_version": a.capabilities.adapter.version,
                    "model_name": a.capabilities.model.name,
                    "model_version": a.capabilities.model.version,
                    "tasks_advertised": list(a.capabilities.tasks_advertised),
                    "fingerprint": a.fingerprint,
                    "health_status": (
                        a.health.status.value if a.health else "unknown"
                    ),
                    "consecutive_health_failures": a.consecutive_health_failures,
                    "approval_status": a.approval_status,
                    "receipt": self._receipt_status_locked(a),
                }
                for a in self._adapters.values()
            ]

    def aggregated_capabilities(self) -> dict[str, Any]:
        """The §11 aggregated capabilities view for OpenNVR UI."""
        with self._lock:
            return {
                "contract_version": "1",
                "sovereignty_mode": self._sovereignty_mode,
                "adapters": {
                    a.name: a.capabilities.model_dump(mode="json")
                    for a in self._adapters.values()
                },
            }

    # ── Inference proxy ────────────────────────────────────────────

    async def proxy_infer(
        self,
        adapter_name: str,
        payload: dict[str, Any],
        correlation_id: str,
    ) -> tuple[int, dict[str, Any]]:
        """Forward a JSON inference request to a registered adapter,
        threading the correlation_id header. Returns ``(status_code, body)``.

        Audit emission is the caller's responsibility — the registry
        doesn't know about camera_id or latency budgeting, so the
        FastAPI route emits the right events.
        """
        adapter = self.get(adapter_name)
        if adapter is None:
            raise KeyError(adapter_name)

        # §8 / §11 approval gate — fail closed. A pending / not-fully-
        # approved adapter never reaches the model. We audit the refusal
        # (inference.refused_permission) and raise PermissionError so the
        # HTTP route can map it to a clear 403; the caller does NOT emit
        # its own refusal event for this case (the registry owns it,
        # because only the registry knows the pending-key set).
        if not adapter.is_serving_allowed:
            pending = adapter.pending_keys()
            self._audit.emit(
                AuditEventType.INFERENCE_REFUSED_PERMISSION,
                correlation_id=correlation_id,
                adapter=adapter_name,
                approval_status=adapter.approval_status,
                pending_permissions=pending,
                reason=(
                    "adapter is not fully approved; "
                    f"{len(pending)} permission(s) awaiting operator grant"
                ),
            )
            proxy_metrics.record(adapter_name, "refused", None)
            raise PermissionError(
                f"adapter {adapter_name!r} is {adapter.approval_status}: "
                f"{len(pending)} declared permission(s) await operator "
                f"approval before it may serve inference"
            )

        # Client-observed timing: network hop + adapter queue + inference —
        # what CALLERS experience, complementing the adapter's self-reported
        # histogram (and still recorded when the adapter can't self-report).
        started = time.monotonic()
        try:
            response = await self._client.post(
                f"{adapter.url}/infer",
                json=payload,
                headers={"X-Correlation-Id": correlation_id},
                timeout=infer_timeout_s(),
            )
        except httpx.TimeoutException as exc:
            proxy_metrics.record(
                adapter_name, "timeout", time.monotonic() - started)
            raise AdapterTimeout(
                f"{adapter_name} gave no answer within {infer_timeout_s():.0f} s") from exc
        except Exception:
            proxy_metrics.record(
                adapter_name, "exception", time.monotonic() - started)
            raise
        latency = time.monotonic() - started
        proxy_metrics.record(
            adapter_name,
            "ok" if response.status_code < 400 else "http_error",
            latency,
        )
        try:
            body = response.json()
        except ValueError:
            body = {"status": "error", "raw": response.text[:200]}
        return response.status_code, body

    # ── Background polling ─────────────────────────────────────────

    async def start_polling(self) -> None:
        if self._poll_task is not None:
            return
        self._stop_flag.clear()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop_polling(self) -> None:
        if self._poll_task is None:
            return
        self._stop_flag.set()
        try:
            await self._poll_task
        except asyncio.CancelledError:
            pass
        self._poll_task = None

    async def _poll_loop(self) -> None:
        while not self._stop_flag.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_flag.wait(), timeout=self._poll_interval
                )
                break  # stop flag set
            except asyncio.TimeoutError:
                pass
            names = self.list_names()
            for name in names:
                if self._stop_flag.is_set():
                    break
                try:
                    await self.refresh(name)
                except Exception as exc:
                    logger.exception("refresh failed for %s: %s", name, exc)
            # #371: adapters that should exist but couldn't register yet
            # (seed containers still booting, restored adapters whose
            # container comes up after ours) get another try each cycle.
            if not self._stop_flag.is_set():
                try:
                    await self.retry_pending()
                except Exception as exc:
                    logger.exception("pending-registration retry pass failed: %s", exc)

    # ── Helpers ────────────────────────────────────────────────────

    def _requires_approval(self, permissions: Permissions) -> bool:
        """True if any non-default permission is declared. §8 says these
        require operator approval — the audit event flags this for the
        downstream approval-UI."""
        return (
            permissions.gpu
            or bool(permissions.network_egress)
            or bool(permissions.host_filesystem)
            or bool(permissions.shared_memory_paths)
            or permissions.host_metadata
        )
