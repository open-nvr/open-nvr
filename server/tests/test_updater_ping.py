# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The install count (updater/ping.py).

It is off unless the owner said yes, sends exactly three fields once a day,
leaves nothing on disk when turned off, and can never break or slow the
update check it rides on.
"""

from __future__ import annotations

import argparse
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from updater import cli, ping

DAY1 = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
DAY2 = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class Recorder:
    def __init__(self, answer: bool = True):
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.answer = answer

    def __call__(self, url: str, body: dict[str, str]) -> bool:
        self.calls.append((url, body))
        return self.answer


def boom(url: str, body: dict[str, str]) -> bool:
    raise RuntimeError("no network")


@pytest.mark.parametrize("env", [{}, {"INSTALL_COUNT": ""}, {"INSTALL_COUNT": "off"}, {"INSTALL_COUNT": "no"},
                                 {"INSTALL_COUNT": "maybe"}, {"UPDATE_CHECK": "true"}])
def test_nothing_is_sent_unless_the_owner_said_yes(tmp_path: Path, env):
    post = Recorder()
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", post=post) == "off"
    assert post.calls == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("air", ["on", "true", "yes", "1", " ON "])
def test_an_air_gapped_site_is_never_counted(tmp_path: Path, air):
    """AIR_GAPPED=on wins over INSTALL_COUNT=on: an air-gapped site sends the
    project nothing (docs/WHAT_OPENNVR_SENDS.md)."""
    post = Recorder()
    env = {"INSTALL_COUNT": "on", "AIR_GAPPED": air}
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", post=post) == "off"
    assert post.calls == []
    assert list(tmp_path.iterdir()) == []


def test_air_gapped_off_does_not_stop_a_count_that_is_on(tmp_path: Path):
    assert ping.enabled({"INSTALL_COUNT": "on", "AIR_GAPPED": "off"})
    assert ping.enabled({"INSTALL_COUNT": "on", "AIR_GAPPED": ""})


def test_what_is_sent_is_exactly_an_id_the_version_and_the_platform(tmp_path: Path):
    post = Recorder()
    assert ping.send(tmp_path, {"INSTALL_COUNT": "on"}, "0.1.12", "linux/arm64", now=DAY1, post=post) == "sent"
    [(url, body)] = post.calls
    assert url == "https://updates.opennvr.org/v1/ping"
    assert set(body) == {"id", "version", "platform"}
    assert UUID.match(body["id"])
    assert (body["version"], body["platform"]) == ("0.1.12", "linux/arm64")


def test_once_a_day_with_the_same_id(tmp_path: Path):
    post = Recorder()
    env = {"INSTALL_COUNT": "ON"}
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=post) == "sent"
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=post) == "already"
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY2, post=post) == "sent"
    assert len(post.calls) == 2
    assert post.calls[0][1]["id"] == post.calls[1][1]["id"]


def test_an_update_is_reported_the_same_day(tmp_path: Path):
    post = Recorder()
    env = {"INSTALL_COUNT": "on"}
    ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=post)
    assert ping.send(tmp_path, env, "0.1.13", "linux/arm64", now=DAY1, post=post) == "sent"
    assert [b["version"] for _, b in post.calls] == ["0.1.12", "0.1.13"]


def test_a_failure_is_silent_and_tried_again_at_the_next_check(tmp_path: Path):
    env = {"INSTALL_COUNT": "on"}
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=boom) == "failed"
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=Recorder(False)) == "failed"
    post = Recorder()
    assert ping.send(tmp_path, env, "0.1.12", "linux/arm64", now=DAY1, post=post) == "sent"
    assert len(post.calls) == 1


def test_turning_it_off_deletes_the_id_and_a_new_yes_makes_a_new_one(tmp_path: Path):
    post = Recorder()
    ping.send(tmp_path, {"INSTALL_COUNT": "on"}, "0.1.12", "linux/arm64", now=DAY1, post=post)
    assert (tmp_path / ping.ID_FILE).is_file()
    assert ping.send(tmp_path, {"INSTALL_COUNT": "off"}, "0.1.12", "linux/arm64", now=DAY1, post=post) == "off"
    assert list(tmp_path.iterdir()) == []
    ping.send(tmp_path, {"INSTALL_COUNT": "on"}, "0.1.12", "linux/arm64", now=DAY1, post=post)
    assert post.calls[0][1]["id"] != post.calls[1][1]["id"]


def test_a_damaged_id_file_is_replaced_not_sent(tmp_path: Path):
    (tmp_path / ping.ID_FILE).write_text("my-hostname.example\n", encoding="utf-8")
    post = Recorder()
    ping.send(tmp_path, {"INSTALL_COUNT": "on"}, "0.1.12", "linux/arm64", post=post)
    assert UUID.match(post.calls[0][1]["id"])


@pytest.mark.parametrize(("version", "platform"), [("", "linux/arm64"), ("0.1.12 beta", "linux/arm64"),
                                                   ("0.1.12", ""), ("0.1.12", "linux/arm64; rm -rf")])
def test_values_that_are_not_plain_tokens_are_not_sent(tmp_path: Path, version, platform):
    post = Recorder()
    assert ping.send(tmp_path, {"INSTALL_COUNT": "on"}, version, platform, post=post) == "skipped"
    assert post.calls == []


def test_a_mirror_of_the_service_can_be_named_in_env(tmp_path: Path):
    post = Recorder()
    env = {"INSTALL_COUNT": "on", "OPENNVR_NOTIFY_URL": "https://count.example.org/"}
    ping.send(tmp_path, env, "0.1.12", "linux/amd64", post=post)
    assert post.calls[0][0] == "https://count.example.org/v1/ping"


def _check_args(tmp_path: Path, **over) -> argparse.Namespace:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    work = tmp_path / "work"
    return argparse.Namespace(**{"work": work, "repo": repo, "bundle": None, "platform": "linux/arm64",
                                 "installed_version": "0.1.12", **over})


def test_the_update_check_counts_when_on_and_keeps_its_own_answer(tmp_path: Path, monkeypatch):
    a = _check_args(tmp_path)
    (a.repo / ".env").write_text("INSTALL_COUNT=on\n", encoding="utf-8")
    seen = []
    monkeypatch.setattr(cli, "_check", lambda args: 10)
    monkeypatch.setattr(ping, "_post", lambda url, body: seen.append(body) or True)
    monkeypatch.setattr(ping.send, "__kwdefaults__", {**ping.send.__kwdefaults__, "post": ping._post})
    assert cli.cmd_check(a) == 10
    assert [(b["version"], b["platform"]) for b in seen] == [("0.1.12", "linux/arm64")]


def test_the_update_check_sends_nothing_by_default_or_from_a_bundle(tmp_path: Path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_check", lambda args: 0)
    monkeypatch.setattr(ping.send, "__kwdefaults__",
                        {**ping.send.__kwdefaults__, "post": lambda url, body: seen.append(body) or True})
    a = _check_args(tmp_path)
    assert cli.cmd_check(a) == 0                       # no INSTALL_COUNT in .env
    (a.repo / ".env").write_text("INSTALL_COUNT=on\n", encoding="utf-8")
    assert cli.cmd_check(_check_args(tmp_path, bundle=tmp_path / "bundle")) == 0   # an air-gapped update
    assert seen == []
