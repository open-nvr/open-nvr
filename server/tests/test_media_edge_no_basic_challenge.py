# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""No media URL may put up the browser's own sign-in box (issue #1332).

MediaMTX answers a refused request that carried no Authorization header with
``WWW-Authenticate: Basic``, an expired ``?jwt=`` token included, and the
browser turns that into a username/password prompt. nginx strips the header
from every location that forwards to MediaMTX; the player renews its token
on the bare 401."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

CONF = Path(__file__).resolve().parents[2] / "nginx" / "opennvr.conf"


def _locations() -> dict[str, str]:
    """Every ``location`` block of the server, by its header line."""
    text = CONF.read_text(encoding="utf-8")
    blocks: dict[str, str] = {}
    for m in re.finditer(r"^\s*location\s+([^{]+?)\s*\{", text, re.M):
        depth, i = 1, m.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        blocks[m.group(1)] = text[m.end():i]
    return blocks


def _mediamtx_locations() -> dict[str, str]:
    return {k: v for k, v in _locations().items() if "mediamtx:" in v}


def test_every_mediamtx_location_is_found():
    # The four this file is about; a new one is covered by the next test.
    assert {"/webrtc/", "/hls/", "= /playback/get", "= /playback/list"} <= set(_mediamtx_locations())


@pytest.mark.parametrize("location", sorted(_mediamtx_locations()))
def test_mediamtx_basic_challenge_never_reaches_the_browser(location):
    body = _mediamtx_locations()[location]
    assert re.search(r"^\s*proxy_hide_header\s+WWW-Authenticate\s*;", body, re.M), (
        f"location {location} forwards to MediaMTX without proxy_hide_header WWW-Authenticate"
    )
