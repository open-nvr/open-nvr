# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Missing images are downloaded before up, as a step. (installation review, P0-11)

The installer pulled the base compose file only; the overlays' images (the
hardware flavour, apps, examples) were then pulled inside `up`, unnamed.
start.sh and start.ps1 now download the resolved set's missing images first
with `pull --ignore-buildable --policy missing`, which contacts no registry
when every image is present (restarts, air-gapped sites).
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")
START_PS1 = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8-sig")


def _func(src: str, name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", src, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


def _calls(help_text: str) -> list[str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    script = (
        'RUN_STEP=""\nrun_step() { RUN_STEP="$1"; echo "STEP:$1"; }\n'
        "docker() {\n"
        '  if [ "$*" = "compose pull --help" ]; then printf "%s\\n" "' + help_text + '"; return 0; fi\n'
        '  echo "DOCKER:$*"\n}\n'
        + _func(START_SH, "with_retry")
        + _func(START_SH, "pull_missing_images")
        + 'pull_missing_images "-f docker-compose.yml -f docker-compose.apps.yml"\n'
    )
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    return r.stdout.decode().splitlines()


def test_the_resolved_sets_missing_images_are_pulled_as_a_named_step():
    out = _calls("      --policy string   Apply pull policy")
    assert out == [
        "STEP:Downloading the images",
        "DOCKER:compose -f docker-compose.yml -f docker-compose.apps.yml pull --ignore-buildable --policy missing",
        "STEP:",
    ]


def test_an_older_compose_is_left_to_up():
    assert _calls("      --ignore-buildable   Ignore images that can be built") == []


def test_up_and_build_pull_before_starting():
    for fn in ("run_up", "run_build"):
        body = _func(START_SH, fn)
        assert body.index('pull_missing_images "$ARGS"') < body.index("$ARGS up -d")
    for fn in ("Invoke-Up", "Invoke-Build"):
        body = re.search(rf"^function {fn} \{{.*?\n^\}}", START_PS1, re.M | re.S).group(0)
        assert body.index("Invoke-PullMissingImages -ComposeArgs $ca") < body.index("@ca up -d")
