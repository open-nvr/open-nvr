# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The two suite-wide speed-ups in conftest.py reach what they are meant to,
and nothing else."""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import create_engine, text


def test_sqlite_files_are_not_synced(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA synchronous")).scalar() == 0
    engine.dispose()


def test_a_test_net_camera_is_refused_at_once():
    async def connect():
        await asyncio.wait_for(asyncio.open_connection("192.0.2.3", 80), timeout=1)

    with pytest.raises(ConnectionRefusedError, match="TEST-NET"):
        asyncio.run(connect())


def test_other_addresses_still_connect():
    async def round_trip():
        async def hello(_reader, writer):
            writer.write(b"hello")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(hello, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            data = await reader.read()
            writer.close()
            return data

    assert asyncio.run(round_trip()) == b"hello"
