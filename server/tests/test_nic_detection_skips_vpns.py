# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""VPNs and bridges are not networks to choose between. (installation review, P0-8)

On a board with one cable and Tailscale (2026-12-02), tailscale0 counted as a
second network: `start.sh up` asked the camera/operator topology question,
which does not apply to a VPN, and its menu printed `\\033[1;37m1)` raw.
detect_routable_nics now leaves out VPN tunnels (by name and by Tailscale's
CGNAT range) and VM/container bridges; detect_advertise_nics still offers
the VPN address to viewers. The tests run the real functions with a fake `ip`.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")

IP_OUTPUT = """\
2: eth0    inet 192.168.0.105/24 brd 192.168.0.255 scope global eth0
3: wlan0    inet 192.168.31.36/24 brd 192.168.31.255 scope global wlan0
4: tailscale0    inet 100.97.202.16/32 scope global tailscale0
5: wg0    inet 10.8.0.2/24 scope global wg0
6: ztabcdef    inet 10.147.17.5/24 scope global ztabcdef
7: virbr0    inet 192.168.122.1/24 scope global virbr0
8: docker0    inet 172.17.0.1/16 scope global docker0
9: br-1a2b3c    inet 172.18.0.1/16 scope global br-1a2b3c
10: oddvpn    inet 100.80.1.2/24 scope global oddvpn
"""


def _func(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", START_SH, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


def _bash(body: str) -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    fake_ip = "ip() { cat <<'IPEOF'\n" + IP_OUTPUT + "IPEOF\n}\n"
    script = fake_ip + "".join(_func(n) for n in (
        "is_vpn_tunnel_source", "detect_all_nics", "detect_routable_nics", "detect_advertise_nics")) + body
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    return r.stdout.decode("utf-8", "replace")


def test_only_the_lan_and_wifi_are_networks_to_choose_between():
    assert _bash("detect_routable_nics\n").split() == ["eth0:192.168.0.105", "wlan0:192.168.31.36"]


def test_viewers_are_still_offered_the_vpn_addresses():
    adv = _bash("detect_advertise_nics\n").split()
    assert "tailscale0:100.97.202.16" in adv and "wg0:10.8.0.2" in adv
    assert not any(a.startswith(("virbr0", "docker0", "br-")) for a in adv)


def test_the_topology_menu_prints_colours_not_escape_codes():
    m = re.search(r'^\s+printf "    (%.)%d\)', START_SH, re.M)
    assert m and m.group(1) == "%b", "the interface list must print colours with %b"
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    out = subprocess.run([bash, "-c", r"""WHITE='\033[1;37m'; NC='\033[0m'; GRAY='\033[0;90m'
printf "    %b%d)%b %-14s %b%s%b\n" "$WHITE" 1 "$NC" eth0 "$GRAY" 192.168.0.105 "$NC" """],
                         capture_output=True).stdout
    assert b"\\033" not in out and b"\x1b[1;37m1)" in out
