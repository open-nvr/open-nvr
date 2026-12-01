# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""Selling an app — `entitlement`, `trial`, signed licences, the gate.

Demonstrates: `pricing`, `price_note`, `entitlement="license_key"`,
`trial`, `ContractMixin.verify_license` (with `previous` and `server_id`),
`opennvr_app_sdk.licensing.make_verifier`, `FileTrialStore`, `Gate`,
`ContractMixin.on_entitlement_update`, `UserContext`, `current_user`.

OpenNVR takes no fee. The platform gives you the hook and stays out of
the transaction: the administrator enters a key (or starts your trial) in
the catalog, core asks YOUR code whether it is valid, stores the key
encrypted and re-delivers your verdict on the live config poll. What you
sell, how you price it and who you sell to are yours.

This example uses the SDK's licence checker (`pip install
"opennvr-app-sdk[licensing]"`): Ed25519-signed licences checked offline,
a built-in trial, licences made out to one server, and a gate that stops
work the moment a licence or trial ends. Make your own keys with
`opennvr-licence keygen` and sign licences with `opennvr-licence sign`;
your private key never ships with the app.

See sdk/opennvr-app-sdk/LICENSING.md for why the SDK's Apache-2.0 licence
lets you ship this closed if you want to.
"""
from typing import Any

from opennvr_app_sdk import AppManifest, Detector, Param, current_user
from opennvr_app_sdk.licensing import FileTrialStore, Gate, make_verifier, public_key_from_b64

# Your public key, printed by `opennvr-licence keygen --out anpr-pro-k1`.
# (A demo value: replace it with yours. The private half stays offline.)
PUBLIC_KEYS = {"k1": "r6ZC5CtLS6iBHlvfunOGZrk2dWo3kae-xeArjJT6NiE"}

# The built-in trial: the catalog offers "Start a 14-day trial".
TRIAL = {"days": 14, "limits": {"cameras": 2}}

MANIFEST = AppManifest(
    id="anpr-pro",
    name="ANPR Pro",
    version="2.0.0",
    category="vehicle",
    summary="Plate recognition with a site-tuned model.",
    params=[Param("max_cameras", int, default=2,
                  description="Cameras a licence without a camera limit covers.")],
    pricing="paid",
    price_note="$29 / camera / year — 14-day trial",
    entitlement="license_key",           # ← the gate
    trial=TRIAL,
)


class AnprPro(Detector):
    manifest = MANIFEST
    #: On the app's lasting data volume: the trial start and the last
    #: verdict survive a restart (and core's record survives a reinstall).
    licence_file = "/data/licence.json"

    def setup(self) -> None:
        store = FileTrialStore(self.licence_file)
        self.gate = Gate(store)
        self.verify = make_verifier(
            self.manifest.id,
            keys={kid: public_key_from_b64(raw) for kid, raw in PUBLIC_KEYS.items()},
            store=store,
            gate=self.gate,
            trial_terms=TRIAL,
        )

    def camera_limit(self) -> int:
        """Cameras the licence covers: its own limit, else the param.
        Serve the first N of your cameras, in a stable order."""
        return self.gate.limit("cameras") or self.cfg.max_cameras

    def on_detections(self, camera_id, detections, event):
        # No licence (or it ended a second ago): do no work.
        if not self.gate.allowed():
            return []
        return []

    # ── The licence gate ───────────────────────────────────────────

    def verify_license(self, license_key: str, *, previous: dict[str, Any] | None = None,
                       server_id: str | None = None) -> dict[str, Any]:
        """Core calls this (POST /entitlement/verify) when an
        administrator enters a key, starts the trial (the key "trial"),
        and on its daily re-check. `previous` is core's last verdict
        with its lasting trial record, so a reinstall cannot start the
        trial again; `server_id` is this OpenNVR server's ID, for
        licences made out to one server. The verdict's message is shown
        to the administrator."""
        return self.verify(license_key, previous=previous, server_id=server_id)

    def on_entitlement_update(self, entitlement: dict[str, Any]) -> None:
        """Called when core (re-)delivers a verdict — at boot and on
        every config poll. The gate keeps it, so a restart knows it
        before the first poll; this must be idempotent."""
        self.gate.update(entitlement)

    # ── Who is asking ──────────────────────────────────────────────

    def on_action(self, name: str, params: dict[str, Any]) -> Any:
        """Actions are operator verbs: core's proxy is user-JWT only, so
        `current_user()` is a real person, never a service. Use it to
        scope what an action may touch."""
        user = current_user()                     # -> UserContext | None
        if name == "licence":
            return self.gate.status()             # for the app's own page
        if name == "export":
            if user is None:
                raise ValueError("this action requires a signed-in operator")
            # The operator's own per-camera permissions, enforced here.
            cameras = user.visible(params.get("cameras") or [])
            return {"exported": len(cameras), "by": user.username}
        raise KeyError(name)
