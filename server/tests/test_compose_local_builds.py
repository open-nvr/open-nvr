"""Apps built from the checkout never ask a registry for `:local-build`.

`docker compose up -d <app>` with the default `pull_policy: missing`
tries Docker Hub for `opennvr/<app>:local-build` before building it, and
prints "pull access denied … repository does not exist" on every clean
install — noise that reads like a failure. Every locally built service
must carry `pull_policy: ${APPS_PULL_POLICY:-build}`, and the installer
must flip it to `missing` when it pins a published image, or a pin would
be built over instead of pulled.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY = "pull_policy: ${APPS_PULL_POLICY:-build}"


def _local_build_services(text: str) -> list[tuple[str, str]]:
    """(service, next line) for every image built from the checkout —
    a `:local-build` / `:local` tag under the unpublished `opennvr/`
    namespace. Registry images (ghcr.io/…) are not the concern."""
    lines = text.split("\n")
    out, svc = [], "?"
    for i, line in enumerate(lines):
        m = re.match(r"^  ([a-z0-9-]+):$", line)
        if m:
            svc = m.group(1)
        if re.match(r"^\s+image: (\$\{[A-Z_]+_IMAGE:-)?opennvr/[a-z-]+:local(-build)?\}?\s*$", line):
            out.append((svc, lines[i + 1].strip() if i + 1 < len(lines) else ""))
    return out


def test_every_local_build_service_builds_without_asking_a_registry():
    for fname in ("docker-compose.yml", "docker-compose.apps.yml",
                  "docker-compose.camera-agent.yml", "docker-compose.installer.yml"):
        found = _local_build_services((REPO_ROOT / fname).read_text(encoding="utf-8"))
        assert found, f"{fname}: no local-build services found — the pattern drifted"
        missing = [svc for svc, nxt in found if nxt != POLICY]
        assert not missing, f"{fname}: add `{POLICY}` right after the image line of: {missing}"


def test_a_pinned_install_pulls_the_pin_instead_of_building_over_it():
    src = (REPO_ROOT / "scripts" / "app-installer" / "reconciler.py").read_text(encoding="utf-8")
    body = src[src.index("def _run_env("):]
    body = body[:body.index("\ndef ", 10)]
    assert '"APPS_PULL_POLICY": "missing"' in body


def test_no_two_services_build_the_same_image_tag():
    """Compose v5 labels a built image with the service that built it
    (`com.docker.compose.service`), so two services that build one tag
    produce two different images and the tag flips between them from one
    `up` to the next: the app's container was replaced on every
    ./start.sh with nothing changed (Ventuno Q, 2026-12-22). Each service
    that builds must own its default tag; the `${<ID>_IMAGE}` pin slot may
    be shared, because a pinned image is pulled, not built."""
    for fname in ("docker-compose.yml", "docker-compose.apps.yml",
                  "docker-compose.camera-agent.yml", "docker-compose.installer.yml",
                  "docker-compose.webcams.yml", "docker-compose.lan-discovery.yml"):
        text = (REPO_ROOT / fname).read_text(encoding="utf-8")
        owners: dict[str, list[str]] = {}
        svc = "?"
        for line in text.split("\n"):
            m = re.match(r"^  ([a-z0-9-]+):$", line)
            if m:
                svc = m.group(1)
            m = re.match(r"^\s+image: (?:\$\{[A-Z_]+:-)?(opennvr/[a-z0-9-]+:local(?:-build)?)\}?\s*$", line)
            if m:
                owners.setdefault(m.group(1), []).append(svc)
        shared = {tag: svcs for tag, svcs in owners.items() if len(svcs) > 1}
        assert not shared, f"{fname}: more than one service builds the same tag: {shared}"


def test_a_config_step_and_its_app_share_the_pin_slot():
    """The installer pins an app with one variable (`<ID>_IMAGE`); the
    config step must read the same one, or a pinned install would still
    build the config step from the checkout."""
    text = (REPO_ROOT / "docker-compose.apps.yml").read_text(encoding="utf-8")
    slots: dict[str, str] = {}
    svc = "?"
    for line in text.split("\n"):
        m = re.match(r"^  ([a-z0-9-]+):$", line)
        if m:
            svc = m.group(1)
        m = re.match(r"^\s+image: \$\{([A-Z_]+_IMAGE):-opennvr/([a-z0-9-]+):local-build\}\s*$", line)
        if m:
            slots[svc] = m.group(1)
            if svc.endswith("-config-init"):
                assert m.group(2) == svc, f"{svc}: default tag should be opennvr/{svc}:local-build"
    pairs = [s for s in slots if s.endswith("-config-init")]
    assert len(pairs) >= 17, f"only {len(pairs)} config steps found — the pattern drifted"
    for init in pairs:
        app = init[: -len("-config-init")]
        assert slots.get(app) == slots[init], f"{init} and {app} read different pin variables"
