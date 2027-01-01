# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cloud pushes that were on before a restart start again.

A running push is an FFmpeg child of the server process and nothing else
remembered it, so after an update or a power cut every target stayed
stopped until someone pressed Start. ``resume_enabled_streams`` starts
the saved targets marked enabled, once, at start-up.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture


class _Service:
    def __init__(self, outcomes=None):
        self.started: list[str] = []
        self.outcomes = outcomes or {}

    async def start_stream(self, target_id, target, db=None):
        self.started.append(target_id)
        outcome = self.outcomes.get(target_id, "started")
        if outcome == "raise":
            raise RuntimeError("boom")
        return {"status": outcome, "target_id": target_id}


@pytest.fixture
def ctx(env, monkeypatch):  # noqa: F811 - the shared fixture
    import services.cloud_streaming_service as css

    def save(target_id, camera_id=1, enabled=True, server_url="rtmp://example.invalid/live"):
        db = env.Session()
        try:
            css.save_cloud_stream_target(db, css.CloudStreamTarget(
                target_id=target_id, camera_id=camera_id, enabled=enabled,
                server_url=server_url, stream_key="k"))
        finally:
            db.close()

    def resume(service, mode="hybrid"):
        monkeypatch.setattr(css.settings, "deployment_mode", mode, raising=False)
        monkeypatch.setattr(css.CloudStreamingService, "get_instance", classmethod(lambda cls: service))
        db = env.Session()
        try:
            return asyncio.run(css.resume_enabled_streams(db))
        finally:
            db.close()

    env.save, env.resume = save, resume
    return env


def test_enabled_targets_start_and_stopped_ones_stay_stopped(ctx):
    ctx.save("on-1")
    ctx.save("on-2", camera_id=2)
    ctx.save("off", enabled=False)
    service = _Service()
    result = ctx.resume(service)
    assert sorted(service.started) == ["on-1", "on-2"]
    assert sorted(result["started"]) == ["on-1", "on-2"] and not result["failed"]


def test_nothing_starts_in_offline_mode(ctx):
    ctx.save("on-1")
    service = _Service()
    assert ctx.resume(service, mode="offline") == {"started": [], "skipped": [], "failed": []}
    assert service.started == []


def test_one_bad_target_does_not_stop_the_rest(ctx):
    for name in ("bad", "error", "good"):
        ctx.save(name)
    ctx.save("no-url", server_url="")
    service = _Service({"bad": "raise", "error": "error"})
    result = ctx.resume(service)
    assert result["started"] == ["good"] and sorted(result["failed"]) == ["bad", "error"]
    assert result["skipped"] == ["no-url"] and "no-url" not in service.started


def test_no_saved_targets_is_not_an_error(ctx):
    assert ctx.resume(_Service()) == {"started": [], "skipped": [], "failed": []}
