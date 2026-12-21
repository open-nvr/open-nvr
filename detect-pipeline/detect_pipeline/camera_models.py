# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A detector model for one camera: the camera's own profile.

The service runs one detector for every camera (profiles.py). A camera may
choose another profile in its detection settings: a gate camera on the
accurate model while the rest run the fast one, or the reverse. This keeps
the extra detectors: one per catalogue entry in use, built the first time a
camera asks for it and shared by every camera that asks for the same one.

Rules:

* A camera that chooses the entry the service already runs gets the
  service's detector. No second copy of a model is ever loaded.
* A choice this box cannot run (another chip, file missing or changed, or
  the model did not load) leaves the camera on the service's detector, with
  the reason logged and shown in the status document. A camera is never
  left detecting nothing because of this setting.
* Every extra model costs memory and shares the same compute, so the
  status document lists which cameras run which model.
* A model, once loaded, stays loaded until the service restarts, even when
  the last camera that chose it goes back to the system's. Unloading under
  a running service is not worth its risk (on the Qualcomm NPU a released
  context can leave buffers behind); a restart frees it. Such a model is
  said out loud: once in the log, and in the status document under
  ``idle_models`` for as long as no camera runs it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .detector import DetectorPool, StubDetector

log = logging.getLogger("detect_pipeline.camera_models")


@dataclass(frozen=True)
class Built:
    """What a worker needs to run one catalogue entry."""

    entry_id: str
    summary: str
    factory: Callable            # zero-arg, builds one detector
    model_size: int
    model_id: str
    # The very model the service runs (matters on hand settings, where the
    # service's detector is no catalogue entry): nothing extra is loaded.
    same_as_service: bool = False


@dataclass(frozen=True)
class Choice:
    """The detector for one camera's worker."""

    detector: object
    model_size: int
    model_id: str
    entry_id: str


class CameraModels:
    """``build(profile)`` returns ``(Built, None)`` or ``(None, problem)``;
    ``service_entry`` is the id of the entry the service runs (None on hand
    settings); ``pool`` is the size of the shared pool per model (0 = one
    detector per worker), the same rule as the service's own detector.
    """

    def __init__(self, build: Callable[[str], tuple[Built | None, str | None]],
                 service_entry: str | None, pool: int = 0) -> None:
        self._build = build
        self._service_entry = service_entry
        self._pool = pool
        self._lock = threading.Lock()
        # One build at a time: two workers asking for the same profile at
        # once must not both load the model.
        self._build_lock = threading.Lock()
        self._built: dict[str, tuple[Built | None, str | None]] = {}    # by profile
        self._shared: dict[str, DetectorPool] = {}                        # by entry id
        self._cameras: dict[str, dict] = {}                               # last answer per camera
        # The instance loaded to prove a model loads, kept for its first
        # user: a loaded model is never thrown away (on an NPU that costs
        # a second load and can leave buffers behind).
        self._spare: dict[str, object] = {}                               # by entry id
        # Every extra model that was loaded, with its summary: it holds its
        # memory until the service restarts, in use or not.
        self._loaded: dict[str, str] = {}                                 # by entry id
        self._idle_told: set[str] = set()

    def _is_service(self, built: Built) -> bool:
        return built.same_as_service or built.entry_id == self._service_entry

    def _for_profile(self, profile: str) -> tuple[Built | None, str | None]:
        with self._build_lock:
            return self._for_profile_locked(profile)

    def _for_profile_locked(self, profile: str) -> tuple[Built | None, str | None]:
        with self._lock:
            if profile in self._built:
                return self._built[profile]
        built, problem = self._build(profile)
        if built is not None and self._is_service(built):
            pass
        elif built is not None:
            # Load it once before any camera depends on it: a model that
            # does not load must leave the camera on the service's
            # detector, not on a stub that finds nothing.
            try:
                probe = built.factory()
            except Exception as e:      # the factory degrades to a stub; belt and braces
                probe, problem = None, f"did not load: {e}"
            if probe is None or isinstance(probe, StubDetector):
                built, problem = None, problem or "the model did not load (see the detector's log)"
            else:
                with self._lock:
                    self._spare[built.entry_id] = probe
                    self._loaded[built.entry_id] = built.summary
        with self._lock:
            self._built[profile] = (built, problem)
        return built, problem

    def for_camera(self, camera_id: str, profile: str | None) -> Choice | None:
        """The camera's own detector, or None for the service's."""
        if not profile:
            with self._lock:
                self._cameras.pop(camera_id, None)
            self._say_idle()
            return None
        built, problem = self._for_profile(profile)
        note = {"camera": camera_id, "profile": profile, "model": None, "problem": problem}
        choice = None
        if built is None:
            log.warning(
                "tier0 %s: detector profile %s chosen for this camera cannot run here (%s); "
                "the camera stays on the detector the service runs",
                camera_id, profile, problem,
            )
        elif self._is_service(built):
            note["model"] = built.entry_id          # the same model: nothing extra loaded
        else:
            note["model"] = built.entry_id
            if self._pool:
                with self._lock:
                    shared = self._shared.get(built.entry_id)
                    if shared is None:
                        shared = self._shared[built.entry_id] = DetectorPool(built.factory, self._pool)
                        spare = self._spare.pop(built.entry_id, None)
                        if spare is not None:
                            shared.seed(spare)
                detector = shared
            else:
                with self._lock:
                    spare = self._spare.pop(built.entry_id, None)
                detector = spare if spare is not None else built.factory()
            choice = Choice(detector, built.model_size, built.model_id, built.entry_id)
            log.info("tier0 %s: this camera runs %s (its own profile: %s)",
                     camera_id, built.summary, profile)
        with self._lock:
            self._cameras[camera_id] = note
        self._say_idle()
        return choice

    def _in_use(self, running: Mapping | set | list | None) -> set[str]:
        """Entry ids some camera runs now. Called under the lock."""
        return {v["model"] for k, v in self._cameras.items()
                if v.get("model") and (running is None or k in running)}

    def _say_idle(self) -> None:
        """Log, once each time it happens, a model no camera chooses any more."""
        with self._lock:
            used = self._in_use(None)
            self._idle_told &= set(self._loaded) - used        # in use again: say it next time too
            news = [(e, self._loaded[e]) for e in sorted(self._loaded)
                    if e not in used and e not in self._idle_told]
            self._idle_told.update(e for e, _ in news)
        for _, summary in news:
            log.info("tier0: no camera runs %s any more; it stays loaded, and keeps its memory, "
                     "until the detector restarts", summary)

    def idle(self, running: Mapping | set | list | None = None) -> list[dict]:
        """The extra models that are loaded and that no camera runs now, for
        the status document: memory a restart of the detector gives back.
        ``running`` counts only cameras that still have a worker, so a
        camera that was removed does not keep its model "in use"."""
        with self._lock:
            used = self._in_use(running)
            return [{"model": e, "summary": self._loaded[e]}
                    for e in sorted(self._loaded) if e not in used]

    def report(self, running: Mapping | set | list | None = None) -> list[dict]:
        """The cameras with a profile of their own, for the status document;
        ``running`` limits it to cameras that still have a worker."""
        with self._lock:
            rows = [dict(v) for k, v in sorted(self._cameras.items())
                    if running is None or k in running]
        return rows
