# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""``opennvr-app validate [path]`` — check an app before it meets a stack.

Everything the catalog, the registry and a listing reviewer would
trip over, found on the developer's machine in a second:

* the **manifest** — id, version, category, params (names, types,
  defaults), alert types, scopes, actions, state views, commerce
  fields, the licence hook when ``entitlement`` says so;
* the **example config** (``config.example.yml``) loads through the
  app's own ``AppConfig`` — the operator-facing error text is what a
  developer sees first;
* the **listing** (``apps-index-entry.yml``, if present) mirrors the
  manifest — id, name, version, ``requires_tasks``, ``emits`` — and
  carries what the catalog policy requires (author, contact, source
  under the org, ``network_egress``, the org's image ref);
* the **repository shape** — Dockerfile, tests, a licence;
* the **platform rules** (``docs/BUILDING_EFFICIENT_APPS.md``) — the
  source is read, never run, for the patterns that make an app pay for
  work the platform already did: opening a camera stream itself,
  running a model inside the app, calling an adapter around KAI-C, a
  model call on every polled frame, the wide inference subject.

Errors fail the command (exit 1); warnings do not — unless ``--strict``
is given, which fails on a platform-rule warning too (what a catalog
review runs). The manifest is
found by importing the app module named in ``pyproject.toml``'s
``[project.scripts]`` (or the one ``*.py`` that builds an
``AppManifest``), so run it in the app's own environment.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .manifest import ENTITLEMENT_MODES, PRICING_MODELS, AppManifest, Param

_KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
#: The server's limits on a manifest's ``tier0_labels`` (server/schemas.py
#: MAX_ASSIGNMENT_LABELS / MAX_ASSIGNMENT_LABEL_LEN). The labels go onto
#: every camera picked for the app, so the server refuses a manifest over
#: them at registration.
MAX_TIER0_LABELS = 128
MAX_TIER0_LABEL_LEN = 64

_SCOPE_RE = re.compile(r"^events:[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
_SCHEMA_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+\.v\d+$")

#: Categories the catalog groups by (the manifest's own comment + what
#: the shipped apps use). Anything else is a warning, not an error.
KNOWN_CATEGORIES = frozenset({
    "perimeter", "analytics", "vehicle", "doorstep", "forensics", "integration",
    "automation", "notifications", "assistant", "observability", "people", "retail", "safety",
    "fashion",
})
#: The canonical task registry (server/config/tasks.yml) — an unknown
#: task greys the app out in every catalog, so it is worth a warning.
#:
#: A COPY of a list that lives somewhere else, which is the defect class
#: this codebase keeps rediscovering. It had fallen two tasks behind
#: (``pose_estimation``, ``package_detection``) before anyone noticed,
#: and the symptom of that is quiet: a correct manifest gets warned
#: about, and nothing breaks loudly enough to investigate. The SDK ships
#: independently of the server and cannot read the server's config at
#: runtime, so the copy is unavoidable — but an UNCHECKED copy is not.
#: ``server/tests/test_known_tasks_match_registry.py`` fails when this
#: set and ``tasks.yml`` disagree, in either direction.
KNOWN_TASKS = frozenset({
    "object_detection", "face_recognition", "image_captioning", "vqa", "face_detection",
    "person_detection", "license_plate_recognition", "multi_object_tracking",
    "speech_to_text", "text_to_speech", "pose_estimation", "package_detection",
    "embed", "open_vocab_detection", "text_embed",
})
KNOWN_PARAM_TYPES = frozenset({"str", "int", "float", "bool", "list", "dict", "json",
                               "geometry.polygon", "geometry.tripwire", "image", "time_range"})
SEVERITIES = frozenset({"low", "medium", "high", "critical"})
_PY_TYPES = {"str": str, "int": int, "float": (int, float), "bool": bool, "list": list, "dict": dict}


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Platform-rule findings (:func:`check_platform_rules`). Each is
    #: also in ``warnings``; ``--strict`` fails on these and only these.
    rule_findings: list[str] = field(default_factory=list)
    manifest: AppManifest | None = None
    module_name: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, text: str) -> None:
        self.errors.append(text)

    def warn(self, text: str) -> None:
        self.warnings.append(text)

    def note(self, text: str) -> None:
        self.notes.append(text)

    def rule(self, text: str) -> None:
        self.rule_findings.append(text)
        self.warnings.append(text)


# ── finding the app ─────────────────────────────────────────────────


def find_app_module(app_dir: Path) -> str | None:
    """The module that builds the manifest: the ``[project.scripts]``
    target in pyproject.toml, else the one top-level ``*.py`` that
    builds an app — an ``App(`` facade instance or a literal
    ``AppManifest(``."""
    pyproject = app_dir / "pyproject.toml"
    if pyproject.exists():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            data = {}
        for target in (data.get("project", {}).get("scripts") or {}).values():
            module = str(target).split(":", 1)[0].strip()
            if module and (app_dir / f"{module}.py").exists():
                return module
    candidates = [
        p.stem for p in sorted(app_dir.glob("*.py"))
        if any(marker in p.read_text(encoding="utf-8", errors="ignore")
               for marker in ("AppManifest(", "App("))
    ]
    return candidates[0] if len(candidates) == 1 else (None if not candidates else candidates[0])


def facade_app(module: Any) -> Any | None:
    """The module-level :class:`~.facade.App` instance, if the app is
    written against the facade rather than an archetype base."""
    from .facade import App as _App

    for _name, obj in inspect.getmembers(module):
        if isinstance(obj, _App):
            return obj
    return None


def load_manifest(app_dir: Path, module_name: str) -> tuple[AppManifest | None, Any]:
    """Import the module from ``app_dir`` and return ``(manifest, module)``:
    the manifest an :class:`~.facade.App` compiles to, a module-level
    ``AppManifest``, or the ``manifest`` of an archetype subclass
    defined there."""
    sys.path.insert(0, str(app_dir))
    try:
        sys.modules.pop(module_name, None)
        module = importlib.import_module(module_name)
    finally:
        try:
            sys.path.remove(str(app_dir))
        except ValueError:
            pass
    facade = facade_app(module)
    if facade is not None:
        try:
            return facade.manifest(), module
        except (TypeError, ValueError):
            # A malformed facade manifest is a manifest problem, not a
            # discovery problem — fall through and let the other
            # strategies (or the "no manifest" error) report it.
            pass
    for name in ("manifest", "MANIFEST"):
        m = getattr(module, name, None)
        if isinstance(m, AppManifest):
            return m, module
    for _name, obj in inspect.getmembers(module, inspect.isclass):
        if obj.__module__ == module.__name__ and isinstance(getattr(obj, "manifest", None), AppManifest):
            return obj.manifest, module
    for _name, obj in inspect.getmembers(module):
        if isinstance(obj, AppManifest):
            return obj, module
    return None, module


def app_class(module: Any, manifest: AppManifest) -> type | None:
    facade = facade_app(module)
    if facade is not None and facade.id == manifest.id:
        # The facade's compiled Detector is the app class for every
        # check that reads the class (verify_license, render_ui, …).
        return facade.detector_class()
    for _name, obj in inspect.getmembers(module, inspect.isclass):
        if getattr(obj, "manifest", None) is manifest and obj.__module__ == module.__name__:
            return obj
    return None


# ── checks ──────────────────────────────────────────────────────────


def check_manifest(m: AppManifest, report: Report, cls: type | None = None) -> None:
    if not _KEBAB_RE.match(m.id or ""):
        report.error(f"manifest.id {m.id!r} is not kebab-case (lowercase letters, digits, single hyphens)")
    if not (m.name or "").strip():
        report.error("manifest.name is empty")
    if not _SEMVER_RE.match(m.version or ""):
        report.error(f"manifest.version {m.version!r} is not semantic (MAJOR.MINOR.PATCH)")
    if m.category not in KNOWN_CATEGORIES:
        report.warn(f"manifest.category {m.category!r} is not one the catalog groups by "
                    f"({', '.join(sorted(KNOWN_CATEGORIES))}) — it will show under its own heading")
    if not (m.summary or "").strip():
        report.warn("manifest.summary is empty — the catalog card shows 'No summary provided.'")
    for task in m.requires_tasks:
        if task not in KNOWN_TASKS:
            report.warn(f"requires_tasks {task!r} is not a canonical task — no adapter advertises it, "
                        "so the catalog will grey the app out (server/config/tasks.yml)")
    for scope in m.requires_scopes:
        if not _SCOPE_RE.match(scope):
            report.error(f"requires_scopes {scope!r} must look like 'events:<domain>.<event>'")
    if m.subscribes is not None and not re.match(r"^[A-Za-z0-9_.*>-]+$", m.subscribes):
        report.error(f"subscribes {m.subscribes!r} is not a NATS subject pattern")
    # Tier-0 compares labels lowercased, so a "Backpack" here would widen
    # nothing and the app would silently see nothing — the failure this
    # field exists to prevent. Not checked against DETECTION_LABELS: a
    # custom Tier-0 model may emit classes COCO does not have.
    seen_labels: set[str] = set()
    for label in m.tier0_labels:
        if not isinstance(label, str) or not label.strip():
            report.error(f"tier0_labels: {label!r} is not a non-empty string")
            continue
        if label != label.strip().lower():
            report.error(f"tier0_labels: {label!r} must be lowercase with no surrounding "
                         "whitespace (Tier-0 matches labels lowercased)")
        if len(label) > MAX_TIER0_LABEL_LEN:
            report.error(f"tier0_labels: {label[:24]!r}... is longer than "
                         f"{MAX_TIER0_LABEL_LEN} characters; the server refuses the manifest")
        if label in seen_labels:
            report.warn(f"tier0_labels: {label!r} listed twice")
        seen_labels.add(label)
    if len(seen_labels) > MAX_TIER0_LABELS:
        report.error(f"tier0_labels: {len(seen_labels)} labels, the server accepts at most "
                     f"{MAX_TIER0_LABELS} and refuses the app's registration above that")

    seen: set[str] = set()
    for p in m.params:
        _check_param(p, seen, report)
    names = [a.name for a in m.emits]
    for name in names:
        if names.count(name) > 1:
            report.error(f"emits: alert type {name!r} declared twice")
        if not re.match(r"^[a-z0-9_-]+$", name or ""):
            report.error(f"emits: alert type name {name!r} — use lowercase letters, digits, _ or -")
    for a in m.emits:
        if a.severity not in SEVERITIES:
            report.error(f"emits[{a.name}].severity {a.severity!r} must be one of {sorted(SEVERITIES)}")
    action_names = [a.name for a in m.actions]
    for name in action_names:
        if action_names.count(name) > 1:
            report.error(f"actions: {name!r} declared twice")
    _check_entities(m, report, set(action_names))
    view_names = [getattr(v, "name", None) or getattr(v, "title", "") for v in m.state_schema]
    for name in view_names:
        if name and view_names.count(name) > 1:
            report.warn(f"state_schema: two views named {name!r}")

    if m.pricing not in PRICING_MODELS:
        report.error(f"pricing {m.pricing!r} must be one of {sorted(PRICING_MODELS)}")
    if m.entitlement not in ENTITLEMENT_MODES:
        report.error(f"entitlement {m.entitlement!r} must be one of {sorted(ENTITLEMENT_MODES)}")
    if m.pricing != "free" and not (m.price_note or "").strip():
        report.warn("pricing is not 'free' but price_note is empty — say what it costs")
    if m.pricing != "free" and m.entitlement == "none":
        report.warn("a paid app with entitlement='none' can be enabled without a licence — "
                    "declare entitlement='license_key' and implement verify_license if you gate it")
    if m.entitlement == "license_key" and cls is not None:
        impl = getattr(cls, "verify_license", None)
        base = None
        for parent in cls.__mro__[1:]:
            if hasattr(parent, "verify_license"):
                base = getattr(parent, "verify_license")
                break
        if impl is None or impl is base:
            report.error("entitlement='license_key' but the app does not override verify_license() — "
                         "core will never accept a key")
    if m.ui_mode == "external" and not (m.ui_url or "").startswith(("http://", "https://")):
        report.error("ui_mode='external' needs an http(s) ui_url ('{host}' is substituted)")
    if m.has_ui and cls is not None and m.ui_mode == "internal":
        if not any(hasattr(parent, "render_ui") or hasattr(parent, "ui_html") for parent in cls.__mro__):
            report.note("has_ui=True: make sure the contract server serves GET /ui")


def _check_entities(m: AppManifest, report: Report, actions: set[str]) -> None:
    """HA-114 entities: well-formed keys, known platforms, controls that
    name one of the app's own actions, values that say where they come from."""
    from .manifest import ENTITY_CONTROL_PLATFORMS, ENTITY_PLATFORMS

    seen: set[str] = set()
    for e in getattr(m, "entities", None) or []:
        where = f"entities: {e.key!r}"
        if not re.fullmatch(r"[a-z][a-z0-9_]*", e.key or ""):
            report.error(f"{where}: key must be snake_case")
        if e.key in seen:
            report.error(f"{where}: declared twice")
        seen.add(e.key)
        if e.platform not in ENTITY_PLATFORMS:
            report.error(f"{where}: unknown platform {e.platform!r} "
                         f"(one of {', '.join(ENTITY_PLATFORMS)})")
            continue
        if e.platform in ENTITY_CONTROL_PLATFORMS:
            if not e.action:
                report.error(f"{where}: a {e.platform} needs action=")
            elif e.action not in actions:
                report.error(f"{where}: action {e.action!r} is not one of the app's actions")
        elif e.action:
            report.warn(f"{where}: a {e.platform} ignores action=")
        if e.platform not in ("button", "event") and not e.state_path:
            report.error(f"{where}: a {e.platform} needs state_path=")
        if "{camera}" in (e.state_path or "") and not e.per_camera:
            report.error(f"{where}: {{camera}} in state_path needs per_camera=True")


def _check_param(p: Param, seen: set[str], report: Report) -> None:
    if not re.match(r"^[a-z][a-z0-9_]*$", p.name or ""):
        report.error(f"params: name {p.name!r} — use snake_case")
    if p.name in seen:
        report.error(f"params: {p.name!r} declared twice")
    seen.add(p.name)
    type_name = p.type.__name__ if isinstance(p.type, type) else str(p.type)
    if type_name not in KNOWN_PARAM_TYPES:
        report.warn(f"params[{p.name}].type {type_name!r} is not one the catalog form renders "
                    f"({', '.join(sorted(KNOWN_PARAM_TYPES))}) — it falls back to a JSON box")
    if p.default is not None and type_name in _PY_TYPES:
        expected = _PY_TYPES[type_name]
        bad = (type_name in ("int", "float") and isinstance(p.default, bool)) \
            or not isinstance(p.default, expected)
        if bad:
            report.error(f"params[{p.name}].default {p.default!r} is not a {type_name}")
    if type_name == "geometry.polygon" and p.default not in (None, []) and not isinstance(p.default, list):
        report.error(f"params[{p.name}] geometry.polygon default must be a list of points or []")
    if p.required and p.default is not None:
        report.warn(f"params[{p.name}] is required but has a default — one of the two is redundant")
    if p.suggestions and not all(isinstance(s, str) for s in p.suggestions):
        report.error(f"params[{p.name}].suggestions must be strings")
    if p.per_camera and type_name not in ("geometry.polygon", "geometry.tripwire", "list", "dict",
                                          "time_range", "json", "str", "int", "float", "bool"):
        report.warn(f"params[{p.name}] per_camera with type {type_name!r} — the per-camera editor may not render it")


def check_config(app_dir: Path, module: Any, report: Report) -> None:
    example = app_dir / "config.example.yml"
    if not example.exists():
        report.warn("no config.example.yml — operators and the Docker template need one")
        return
    from .config import BaseAppConfig, load_app_config

    facade = facade_app(module)
    cfg_cls = getattr(module, "AppConfig", None)
    if facade is not None and not (isinstance(cfg_cls, type)
                                   and issubclass(cfg_cls, BaseAppConfig)):
        cfg_cls = facade.config_class()
    if not (isinstance(cfg_cls, type) and issubclass(cfg_cls, BaseAppConfig)):
        loader = getattr(module, "load_config", None)
        if callable(loader):
            try:
                loader(example)
                report.note("config.example.yml loads through load_config()")
            except Exception as exc:  # noqa: BLE001
                report.error(f"config.example.yml does not load through load_config(): {exc}")
            return
        report.note("no AppConfig(BaseAppConfig) in the module — config.example.yml checked for base keys only")
        cfg_cls = BaseAppConfig
    try:
        load_app_config(example, cfg_cls)
        report.note(f"config.example.yml loads as {cfg_cls.__name__}")
    except Exception as exc:  # noqa: BLE001
        report.error(f"config.example.yml does not load as {cfg_cls.__name__}: {exc}")


def check_listing(app_dir: Path, m: AppManifest, report: Report) -> None:
    path = app_dir / "apps-index-entry.yml"
    if not path.exists():
        report.note("no apps-index-entry.yml — the listing is checked only when it lives with the app")
        return
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        report.error(f"apps-index-entry.yml is not valid YAML: {exc}")
        return
    entry = raw[0] if isinstance(raw, list) and raw else raw
    if not isinstance(entry, dict):
        report.error("apps-index-entry.yml must hold one mapping (or a one-item list)")
        return
    for key, want in (("id", m.id), ("name", m.name), ("version", str(m.version))):
        if str(entry.get(key, "")) != str(want):
            report.error(f"listing.{key} {entry.get(key)!r} != manifest.{key} {want!r}")
    if sorted(entry.get("requires_tasks") or []) != sorted(m.requires_tasks):
        report.error(f"listing.requires_tasks {entry.get('requires_tasks')!r} != manifest {m.requires_tasks!r}")
    emits = sorted(a.name for a in m.emits)
    if sorted(entry.get("emits") or []) != emits:
        report.error(f"listing.emits {entry.get('emits')!r} != manifest alert types {emits!r}")
    if entry.get("kind", "installable") == "installable":
        for key in ("author", "contact"):
            if not str(entry.get(key) or "").strip() or "example.com" in str(entry.get(key)) \
                    or str(entry.get(key)).startswith("Your "):
                report.error(f"listing.{key} is missing or still the placeholder")
        source = str(entry.get("source") or "")
        if not source.startswith("https://github.com/open-nvr/"):
            report.warn(f"listing.source {source!r} is not a repository under the open-nvr organisation — "
                        "catalog apps live there (docs/CONTRIBUTING_APPS.md)")
        if entry.get("network_egress") is None:
            report.error("listing.network_egress is required ([] if the app never leaves the site)")
        image = str(entry.get("image") or "")
        if image and not image.startswith(f"ghcr.io/open-nvr/{m.id}"):
            report.warn(f"listing.image {image!r} is not ghcr.io/open-nvr/{m.id} — the org's CI publishes there")
        if not entry.get("image_digest"):
            report.note("listing.image_digest not set yet — take it from the publish workflow's summary")
        if str(entry.get("summary") or "").startswith("What "):
            report.warn("listing.summary is still the scaffold placeholder")
    report.note("apps-index-entry.yml mirrors the manifest")


def check_repository(app_dir: Path, report: Report) -> None:
    if not (app_dir / "Dockerfile").exists():
        report.warn("no Dockerfile — the catalog builds one from source")
    if not any((app_dir / "tests").glob("test_*.py")) if (app_dir / "tests").is_dir() else True:
        report.warn("no tests/test_*.py — a listing review expects a green test suite")
    if (app_dir / ".github" / "workflows").is_dir() and not any(
            p.name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING") for p in app_dir.iterdir()):
        report.warn("no LICENSE file — add AGPL-3.0 or Apache-2.0 (your copyright) before the first tag")


# ── the platform rules ──────────────────────────────────────────────
#
# docs/BUILDING_EFFICIENT_APPS.md is the guide; these are its rules a
# program can see. The source is parsed, never imported or run, and
# every finding names the file and line. They are heuristics: a finding
# is a question for the author, and a waiver answers it in the code —
#
#     cap = cv2.VideoCapture(path)   # opennvr: allow[own-decode] reads an uploaded file, not a camera
#
# on the flagged line or the line above. A waiver needs its reason; one
# without is reported as it would have been.

#: rule code -> (rule number in the guide, what to do instead).
PLATFORM_RULES: dict[str, tuple[str, str]] = {
    "own-decode": (
        "1", "the app opens a camera stream or decodes video itself; the platform already "
             "decodes every camera once. Take tracks from the bus and pictures from "
             "nvr.snapshot() / timeline.evidence()"),
    "own-model": (
        "3", "the app loads a model runtime; a model inside an app is outside the box's "
             "inference budget and invisible to every other app. Register it as an adapter "
             "and call it through nvr.ai"),
    "direct-adapter": (
        "3", "the app addresses an adapter's /infer route; every model call goes through "
             "KAI-C (nvr.ai.infer), which is where the queue, the audit line and the "
             "sovereignty rules are"),
    "per-frame-model": (
        "2", "a model is called for every polled frame; call it on a trigger (a Tier-0 "
             "track, a finished visit, a domain event) and on the best frame"),
    "wide-subject": (
        "1", "subscribes to 'opennvr.inference.>' — with Tier-0 consumed, the day a heavy "
             "detector runs on the same camera every object arrives twice. Use "
             "'opennvr.inference.tier0.>' (a stock Detector is not sent the gate records "
             "on it; an app that reads events itself checks is_tier0_frame first)"),
}

_MODEL_RUNTIMES = frozenset({
    "ultralytics", "torch", "torchvision", "onnxruntime", "tensorflow", "tflite_runtime",
    "openvino", "transformers", "open_clip", "easyocr", "paddleocr", "insightface",
    "face_recognition", "mediapipe", "llama_cpp", "ctranslate2", "faster_whisper",
})
_DECODE_MODULES = frozenset({"av", "vlc", "imageio_ffmpeg"})
_ADAPTER_URL_RE = re.compile(r"(?:^|/)infer(?:/stream|/local|/cloud)?/?$")
_WAIVER_RE = re.compile(r"#\s*opennvr:\s*allow\[([a-z-]+)\]\s*(.*)$")
_SKIP_DIRS = frozenset({"tests", "test", ".venv", "venv", "build", "dist", "node_modules",
                        "__pycache__", ".git", "site-packages", "docs", "cookbook",
                        # developer tooling beside the app, not the app
                        "tools", "scripts", "bench"})


def _app_sources(app_dir: Path) -> list[Path]:
    out = []
    for path in sorted(app_dir.rglob("*.py")):
        rel = path.relative_to(app_dir).parts
        if any(part in _SKIP_DIRS or part.startswith(".") for part in rel[:-1]):
            continue
        if rel[-1].startswith("test_") or rel[-1] == "conftest.py":
            continue
        out.append(path)
    return out


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """ids of the Constant nodes that are docstrings — prose, not code."""
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                out.add(id(body[0].value))
    return out


def _call_name(node: ast.Call) -> str:
    """``cv2.VideoCapture`` for ``cv2.VideoCapture(...)``, ``infer`` for ``x.y.infer(...)``'s tail."""
    parts: list[str] = []
    cur: ast.AST = node.func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def _base_names(cls: ast.ClassDef) -> set[str]:
    out = set()
    for base in cls.bases:
        if isinstance(base, ast.Name):
            out.add(base.id)
        elif isinstance(base, ast.Attribute):
            out.add(base.attr)
    return out


def scan_source(source: str, filename: str = "<app>") -> list[tuple[str, int, str]]:
    """The platform-rule findings in one Python source: ``(code, line,
    what was seen)``. Waivers are not applied here."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return []
    docstrings = _docstring_nodes(tree)
    found: list[tuple[str, int, str]] = []

    def add(code: str, node: ast.AST, seen: str) -> None:
        found.append((code, getattr(node, "lineno", 0), seen))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""])
            for name in names:
                root = name.split(".")[0]
                if root in _MODEL_RUNTIMES:
                    add("own-model", node, f"import {root}")
                elif root in _DECODE_MODULES:
                    add("own-decode", node, f"import {root}")
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            tail = name.rsplit(".", 1)[-1]
            if tail == "VideoCapture":
                add("own-decode", node, f"{name}(...)")
            elif tail in ("InferStream", "AsyncInferStream") or name.endswith("ai.stream"):
                add("per-frame-model", node, f"{name}(...) — a per-frame inference session")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings:
            text = node.value.strip()
            low = text.lower()
            if low.startswith(("rtsp://", "rtsps://")):
                add("own-decode", node, "an rtsp:// address")
            elif low in ("ffmpeg", "ffprobe", "gst-launch-1.0"):
                add("own-decode", node, f"runs {low}")
            elif " " not in low and _ADAPTER_URL_RE.search(low) and "/api/v1/infer" not in low:
                add("direct-adapter", node, f"the route {text!r}")
            elif text == "opennvr.inference.>":
                add("wide-subject", node, "the subject 'opennvr.inference.>'")
        elif isinstance(node, ast.ClassDef) and "FrameApp" in _base_names(node):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "on_frame":
                    for call in ast.walk(item):
                        if isinstance(call, ast.Call) and _call_name(call).rsplit(".", 1)[-1] == "infer":
                            add("per-frame-model", call,
                                f"{node.name}.on_frame calls {_call_name(call)}(...)")
                            break
    return found


def _waiver(lines: list[str], lineno: int, code: str) -> str | None:
    """The reason of a waiver for ``code`` on this line or the one
    above; ``""`` when the waiver is there with no reason; None when
    there is none."""
    for idx in (lineno - 1, lineno - 2):
        if 0 <= idx < len(lines):
            m = _WAIVER_RE.search(lines[idx])
            if m and m.group(1) == code:
                return m.group(2).strip()
    return None


def check_platform_rules(app_dir: Path, report: Report) -> None:
    """Read the app's source for what the guide tells an app not to do."""
    seen: set[tuple[str, str]] = set()
    waived = 0
    for path in _app_sources(app_dir):
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = source.splitlines()
        rel = path.relative_to(app_dir).as_posix()
        for code, lineno, what in scan_source(source, rel):
            reason = _waiver(lines, lineno, code)
            if reason:
                waived += 1
                report.note(f"{rel}:{lineno}: [{code}] waived — {reason}")
                continue
            if (code, rel) in seen:          # one finding per rule per file
                continue
            seen.add((code, rel))
            number, advice = PLATFORM_RULES[code]
            missing = " (the waiver on this line gives no reason)" if reason == "" else ""
            report.rule(f"{rel}:{lineno}: [{code}] {what}{missing} — rule {number}: {advice}")
    _check_config_subject(app_dir, report)
    if not report.rule_findings:
        report.note("platform rules: nothing found"
                    + (f" ({waived} waived)" if waived else ""))


def _check_config_subject(app_dir: Path, report: Report) -> None:
    """The wide subject, where an operator would copy it from."""
    for name in ("config.example.yml", "config.docker.yml"):
        path = app_dir / name
        if not path.exists():
            continue
        try:
            import yaml

            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(raw, dict):
            continue
        if str(raw.get("subject_pattern") or "").strip() == "opennvr.inference.>" \
                and raw.get("consume_tier0") is not False:
            number, advice = PLATFORM_RULES["wide-subject"]
            report.rule(f"{name}: [wide-subject] subject_pattern is 'opennvr.inference.>' "
                        f"— rule {number}: {advice}")


# ── entry point ─────────────────────────────────────────────────────


def validate_app(app_dir: Path) -> Report:
    report = Report()
    app_dir = app_dir.resolve()
    if not app_dir.is_dir():
        report.error(f"{app_dir} is not a directory")
        return report
    try:
        _validate_declared(app_dir, report)
    finally:
        # The source is read, not imported, so the platform rules are
        # checked even for an app this environment cannot import.
        check_platform_rules(app_dir, report)
    return report


def _validate_declared(app_dir: Path, report: Report) -> None:
    module_name = find_app_module(app_dir)
    if module_name is None:
        report.error("no app module found — expected a [project.scripts] entry in pyproject.toml "
                     "or a top-level *.py that builds an AppManifest")
        return
    report.module_name = module_name
    try:
        manifest, module = load_manifest(app_dir, module_name)
    except Exception as exc:  # noqa: BLE001
        report.error(f"importing {module_name!r} failed: {exc.__class__.__name__}: {exc}")
        return
    if manifest is None:
        report.error(f"module {module_name!r} defines no AppManifest (module-level or on the app class)")
        return
    report.manifest = manifest
    cls = app_class(module, manifest)
    check_manifest(manifest, report, cls)
    check_config(app_dir, module, report)
    check_listing(app_dir, manifest, report)
    check_repository(app_dir, report)


def print_report(report: Report, app_dir: Path) -> None:
    m = report.manifest
    head = f"{m.id} {m.version} ({m.category})" if m else str(app_dir)
    print(f"opennvr-app validate — {head}")
    for line in report.notes:
        print(f"  · {line}")
    for line in report.warnings:
        print(f"  ! {line}")
    for line in report.errors:
        print(f"  ✗ {line}")
    if report.ok:
        print(f"OK — {len(report.warnings)} warning(s)")
    else:
        print(f"FAILED — {len(report.errors)} error(s), {len(report.warnings)} warning(s)")
