# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Running a migration or stamp inside core leaves core's logging alone. (#1096)

``migrations/env.py`` ran ``fileConfig(alembic.ini)`` every time alembic
loaded it. Inside core that disabled every logger alembic.ini does not name,
core's own ``opennvr.*`` included, and swapped the root handlers (core's
server.log) for one stderr handler at WARN. Core then logged nothing more
until it restarted: on a fresh install (the baseline stamp) and after every
update that carried a migration, and a failed migration was not logged at all.

These run the real env.py through core's own Alembic config builders
(``core.database``), stamping a throwaway SQLite database.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


@pytest.fixture
def core_logging():
    """Core's shape: handlers on the root logger at INFO, opennvr.* loggers
    existing. Everything is put back afterwards, so a regression cannot take
    the rest of the suite's logging with it."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    manager = logging.Logger.manager
    saved_disabled = {name: lg.disabled for name, lg in manager.loggerDict.items()
                      if isinstance(lg, logging.Logger)}
    handler = _Collect()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    core = logging.getLogger("opennvr.main")
    core.setLevel(logging.INFO)
    core.disabled = False
    try:
        yield handler
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        for name, lg in manager.loggerDict.items():
            if isinstance(lg, logging.Logger):
                lg.disabled = saved_disabled.get(name, False)


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    from core.config import settings

    url = f"sqlite:///{(tmp_path / 'stamp.db').as_posix()}"
    monkeypatch.setattr(settings, "database_url", url)  # env.py reads it
    return tmp_path / "stamp.db"


def test_a_stamp_from_core_keeps_cores_logging(core_logging, scratch_db):
    from alembic import command

    from core.database import _make_alembic_config

    cfg = _make_alembic_config()
    assert cfg is not None
    # pytest adds its own capture handlers to the root logger, so compare
    # what is there before and after rather than an exact list.
    before = logging.getLogger().handlers[:]
    command.stamp(cfg, "head")
    # The stamp really ran env.py against the scratch database.
    with sqlite3.connect(scratch_db) as db:
        assert db.execute("SELECT count(*) FROM alembic_version").fetchone()[0] == 1

    core = logging.getLogger("opennvr.main")
    assert core.disabled is False
    assert logging.getLogger().handlers == before and core_logging in before
    assert logging.getLogger().level == logging.INFO
    core.info("still logging after the stamp")
    assert "still logging after the stamp" in core_logging.messages


def test_both_core_config_builders_say_so():
    """run_alembic_migrations() builds its own Config, and so does
    _make_alembic_config() (the stamp); both must carry the flag."""
    src = (REPO_ROOT / "server" / "core" / "database.py").read_text(encoding="utf-8")
    assert src.count("Config(str(") == 2
    assert src.count('.attributes["configure_logger"] = False') == 2


def test_the_command_line_still_configures_logging():
    """Run as `alembic ...`, no attribute is set: env.py still reads
    alembic.ini's logging, as before."""
    env = (REPO_ROOT / "server" / "migrations" / "env.py").read_text(encoding="utf-8")
    assert 'config.attributes.get("configure_logger", True)' in env
    assert "fileConfig(config.config_file_name)" in env
