# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The installer generates missing secrets without asking. (installation review, P0-2)

A fresh install used to open with five questions of the form "PostgreSQL
password is missing or insecure. Use a newly generated value? [Y/n]", for
values nobody types or reads. They read like errors and protected nothing:
the answer was always yes. Now a missing or placeholder secret is generated
silently on every install, one line reports how many, the values are never
printed, and only `reconfigure` still offers to type one.

These run the real functions from scripts/install.sh in bash.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
INSTALL_PS1 = (REPO_ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")

FUNCS = ["ok", "die", "ask_yes_no", "ask_secret", "env_get", "env_set",
         "is_missing_or_placeholder", "ensure_secret_value", "report_secrets"]


def _function(name: str) -> str:
    one = re.search(rf"^{name}\(\) \{{.*\}}$", INSTALL_SH, re.M)
    if one:
        return one.group(0) + "\n"
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALL_SH, re.M | re.S)
    assert m, f"{name} not found in scripts/install.sh"
    return m.group(0)


def _run(tmp_path: Path, env_lines: list[str], mode: str = "install", stdin: str = "") -> tuple[str, dict[str, str]]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    (tmp_path / ".env").write_text("".join(f"{l}\n" for l in env_lines), encoding="utf-8")
    script = (f'set -euo pipefail\nPROJECT_ROOT="{tmp_path.as_posix()}"\nMODE="{mode}"\n'
              "SECRETS_GENERATED=0\nSECRETS_KEPT=0\n"
              + "".join(_function(f) for f in FUNCS)
              + 'ensure_secret_value POSTGRES_PASSWORD "PostgreSQL password" GENERATED-DB-0123456789\n'
              + 'ensure_secret_value SECRET_KEY "JWT signing key" GENERATED-JWT-0123456789\n'
              + "report_secrets\n")
    # Bytes, not text: on Windows a text-mode pipe turns each "\n" into
    # "\r\n", and the installer would read "\r" where a person pressed Enter.
    r = subprocess.run([bash, "-c", script], cwd=tmp_path, input=stdin.encode(), capture_output=True, timeout=30)
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, out
    env = {}
    for line in (tmp_path / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            env[k] = v
    return out, env


def test_a_fresh_install_generates_without_asking_and_never_shows_a_value(tmp_path):
    out, env = _run(tmp_path, ["POSTGRES_PASSWORD=change_me", "SECRET_KEY="])
    assert env["POSTGRES_PASSWORD"] == "GENERATED-DB-0123456789"
    assert env["SECRET_KEY"] == "GENERATED-JWT-0123456789"
    assert "missing or insecure" not in out and "[Y/n]" not in out   # no question
    assert "GENERATED-" not in out                                    # never printed
    assert "Generated 2 secret(s)" in out


def test_real_secrets_are_kept_as_they_are(tmp_path):
    out, env = _run(tmp_path, ["POSTGRES_PASSWORD=a1b2c3d4e5f6a7b8", "SECRET_KEY=0f9e8d7c6b5a4f3e"])
    assert env["POSTGRES_PASSWORD"] == "a1b2c3d4e5f6a7b8" and env["SECRET_KEY"] == "0f9e8d7c6b5a4f3e"
    assert "Kept 2 existing secret(s)" in out and "Generated" not in out
    assert "a1b2c3d4" not in out


def test_reconfigure_still_offers_to_type_one(tmp_path):
    # n to the first offer, then a typed value; Enter (yes) to the second.
    out, env = _run(tmp_path, ["POSTGRES_PASSWORD=change_me", "SECRET_KEY=change_me"],
                    mode="reconfigure", stdin="n\nmy-own-db-password\n\n")
    assert env["POSTGRES_PASSWORD"] == "my-own-db-password"
    assert env["SECRET_KEY"] == "GENERATED-JWT-0123456789"
    assert "my-own-db-password" not in out


def test_the_windows_installer_does_the_same():
    body = INSTALL_PS1[INSTALL_PS1.index("function Ensure-SecretValue"):]
    body = body[: body.index("\nfunction Prepare-Environment")]
    # Asks only in reconfigure; otherwise sets the generated value and counts it.
    assert "$Mode -eq 'reconfigure'" in body
    assert "Set-EnvValue $Key $Generated" in body and "$script:SecretsGenerated++" in body
    assert "Show-SecretsReport" in INSTALL_PS1[INSTALL_PS1.index("function Prepare-Environment"):]
