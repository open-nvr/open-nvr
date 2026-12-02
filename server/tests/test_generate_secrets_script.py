# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""generate-secrets never prints a value and never replaces one in use.
(installation review, P0-9)

The script printed every generated secret to the terminal, and --write
replaced all five, which breaks a running install: the database keeps its
old password, and camera passwords stay encrypted with the old key. The
PowerShell version also left the public example credential key in place
when Python's cryptography package was missing. Both now fill only what is
missing or a placeholder, and print key names, never values.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KEYS = ["POSTGRES_PASSWORD", "SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY", "INTERNAL_API_KEY", "MEDIAMTX_SECRET"]
PLACEHOLDER = re.compile(r"^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy|CKLghtP4rWz8J9vN2xQ5mT7yU8kF6bD3eH1aG4cS0wE=)")


def _runner(kind: str):
    if kind == "sh":
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("no bash")
        return lambda write: [bash, str(REPO_ROOT / "scripts" / "generate-secrets.sh")] + (["--write"] if write else [])
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if ps is None:
        pytest.skip("no PowerShell")
    return lambda write: [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                          str(REPO_ROOT / "scripts" / "generate-secrets.ps1")] + (["-Write"] if write else [])


def _values(env: Path) -> dict[str, str]:
    out = {}
    for line in env.read_text(encoding="utf-8").splitlines():
        k, _, v = line.partition("=")
        if k in KEYS:
            out[k] = re.sub(r"\s+#.*$", "", v).strip()
    return out


def _run(cmd, env: Path) -> str:
    r = subprocess.run(cmd, capture_output=True, timeout=60,
                       env=dict(os.environ, OPENNVR_ENV_FILE=str(env)))
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return r.stdout.decode("utf-8", "replace")


@pytest.mark.parametrize("kind", ["sh", "ps1"])
def test_fills_only_placeholders_and_never_prints_a_value(tmp_path, kind):
    cmd = _runner(kind)
    env = tmp_path / ".env"
    shutil.copy(REPO_ROOT / ".env.example", env)
    # One real secret already in use: it must survive.
    text = env.read_text(encoding="utf-8")
    text = re.sub(r"^POSTGRES_PASSWORD=.*$", "POSTGRES_PASSWORD=in-use-db-pass-1234", text, flags=re.M)
    env.write_text(text, encoding="utf-8", newline="\n")

    dry = _run(cmd(False), env)
    assert env.read_text(encoding="utf-8") == text            # a dry run writes nothing
    assert dry.count("missing or a placeholder") == 4 and "already set, kept" in dry

    out = _run(cmd(True), env)
    vals = _values(env)
    assert vals["POSTGRES_PASSWORD"] == "in-use-db-pass-1234"
    for k in KEYS[1:]:
        assert not PLACEHOLDER.match(vals[k]), k
        assert vals[k] not in out and vals[k] not in dry      # never printed
    assert len(base64.urlsafe_b64decode(vals["CREDENTIAL_ENCRYPTION_KEY"])) == 32   # a valid Fernet key
    assert out.count("generated") == 4

    before = env.read_text(encoding="utf-8")
    again = _run(cmd(True), env)
    assert _values(env) == vals and "Nothing to do" in again  # a second run changes nothing
    assert len(before) > 0


def test_a_missing_env_is_created_private(tmp_path):
    cmd = _runner("sh")
    env = tmp_path / ".env"
    _run(cmd(True), env)
    assert all(not PLACEHOLDER.match(v) for v in _values(env).values())
    if os.name != "nt":
        assert (env.stat().st_mode & 0o777) == 0o600
