# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""Detections and domain events in one app, beside its own server.

Demonstrates: `event_subscriptions`, `on_domain_event`,
`app.on_domain_event`, `handlers_in_thread`, `bus_status`,
`start_in_thread`, `stop_in_thread`.

A full application has two inputs: what the cameras show (Tier-0 tracks)
and what other apps worked out (a plate read, a gate decision). A
`Detector` takes both on one bus connection, in arrival order, so the
app does not open a connection of its own to get the second.

Three things such an app also needs, and gets here:

* its handlers block (a database row, a photo fetched), so they run in a
  worker thread: `handlers_in_thread: true` in the config;
* its main thread belongs to its web server, so the bus side runs
  beside it: `start_in_thread()`;
* its status page says whether the feed is alive: `bus_status()`.
"""
from dataclasses import dataclass
from typing import Any

from opennvr_app_sdk import Alert, App, AppManifest, BaseAppConfig, Detector, DomainEvent

MANIFEST = AppManifest(
    id="gate-and-yard", name="Gate and Yard", version="1.0.0", category="security",
    summary="Watches the yard on tracks and runs the gate on plate reads.",
    requires_tasks=[],
    subscribes="opennvr.inference.tier0.>",
    # Each event family is asked for; the apps bus refuses one that is not.
    requires_scopes=["events:plate.recognized", "events:access.decided"],
)


@dataclass
class AppConfig(BaseAppConfig):
    consume_tier0: bool = True
    subject_pattern: str | None = "opennvr.inference.tier0.>"
    #: on_detections and on_domain_event write to a database: keep them
    #: off the bus loop. One at a time, in arrival order.
    handlers_in_thread: bool = True
    crowd_limit: int = 10


class GateAndYard(Detector):
    manifest = MANIFEST
    #: Schemas, every camera. They arrive in on_domain_event.
    event_subscriptions = ["plate.recognized.v1", "access.decided.v1"]

    def setup(self) -> None:
        self.gate_log: list[tuple[str, str]] = []
        self.other_deciders: set[str] = set()

    def on_detections(self, camera_id, detections, event) -> list[Alert]:
        """Tier-0 tracks, as ordinary detections. Frames only: the gate's
        decision records on the same subjects are never delivered."""
        people = sum(1 for d in detections if d.get("label") == "person")
        if people < getattr(self.cfg, "crowd_limit", 10):
            return []
        return [Alert(title=f"Crowd of {people}", description="More people than the limit.",
                      camera_id=camera_id, severity="high")]

    def on_domain_event(self, event: DomainEvent) -> list[Alert]:
        """Another app's result, for a camera selected for this app."""
        if event.schema == "plate.recognized.v1":
            read = event.typed()                  # PlateRecognized, or None
            if read is not None:
                self.gate_log.append((event.camera_id, read.plate_text))
        elif event.producer != f"app:{MANIFEST.id}":
            # Someone else answers for this gate: this app stays quiet there.
            self.other_deciders.add(event.camera_id)
        return []

    def state_snapshot(self) -> dict[str, Any]:
        # What the app's own status page shows about its feed.
        return {"bus": self.bus_status(), "gate_reads": len(self.gate_log)}


def start_beside_a_web_server(detector: GateAndYard) -> dict[str, Any]:
    """The web server owns the main thread; the bus side runs beside it.
    Call from the server's startup hook, and `stop_in_thread()` from its
    shutdown hook."""
    detector.start_in_thread()
    return detector.bus_status()


# ── The same two inputs on the facade ───────────────────────────────

app = App("yard-facade", name="Yard", summary="Tracks and plate reads on the facade.")


@app.on_detection("person")
def person(event) -> None:
    app.store["people_seen"] = app.store.get("people_seen", 0) + 1


@app.on_domain_event("plate.recognized.v1")       # the scope is added to the manifest
def plate(event: DomainEvent) -> None:
    app.store["last_plate"] = event.payload.get("plate_text")
