# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Ask a person answered from Telegram: the question out, taps in, checked."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_workflow_telegram_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.database import Base  # noqa: E402
from models import (  # noqa: E402
    Camera,
    InstalledApp,
    Integration,
    Role,
    User,
    Workflow,
    WorkflowApproval,
    WorkflowRun,
    WorkflowRunStep,
    WorkflowVersion,
)
from workflows import telegram  # noqa: E402
from workflows.engine import Engine  # noqa: E402

T0 = datetime(2026, 11, 29, 2, 14, 0, tzinfo=UTC)
CHAT = "-1001"

FLOW = """workflow: v1
name: Gate
when:
  alert: { app: intrusion-detection }
then:
  - ask_person:
      who: role:guard
      message: "Someone at the gate. Let in?"
      replies: ["Let in", "Refuse"]
      default: "Refuse"
    "Let in": [ log: "let in" ]
    "Refuse": [ log: "refused" ]
"""


@pytest.fixture()
def env(monkeypatch):
    sql = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(sql)
    make = sessionmaker(bind=sql)
    db = make()
    db.add(Role(id=1, name="nobody", description="no permissions"))
    db.add(User(id=1, username="owner", email="o@x.test", hashed_password="x", is_active=True, role_id=1,
                is_superuser=True))
    db.add(User(id=2, username="guard1", email="g@x.test", hashed_password="x", is_active=True, role_id=1,
                is_superuser=True))
    db.add(User(id=3, username="viewer", email="v@x.test", hashed_password="x", is_active=True, role_id=1))
    db.add(User(id=4, username="gone", email="x@x.test", hashed_password="x", is_active=False, role_id=1,
                is_superuser=True))
    db.add(Camera(id=3, name="Gate", ip_address="10.0.0.3", owner_id=1, username="admin"))
    db.add(InstalledApp(id="intrusion-detection", name="i", version="1", url="http://i",
                        manifest_json={"actions": []}, config_json={}))
    db.add(Integration(name="guards", type="telegram", enabled=True, config={
        "token": "1:a", "chat_id": CHAT, "approvals": True,
        "approvers": "111 = guard1\n333 = viewer, 444 = gone"}))
    db.add(Integration(name="alerts-only", type="telegram", enabled=True,
                       config={"token": "2:b", "chat_id": "-2"}))
    db.commit()
    e = Engine(make, client=lambda: None, now=lambda: T0, hardware="cpu", max_side=0)
    asked = []
    e.approval_hooks.append(lambda aid: _record(asked, aid))
    yield _types.SimpleNamespace(db=db, engine=e, make=make, asked=asked)
    db.close()
    sql.dispose()


async def _record(into, aid):
    into.append(aid)


def start(env, state="on"):
    wf = Workflow(name="Gate", state=state, current_version=1)
    wf.versions.append(WorkflowVersion(version=1, yaml=FLOW))
    env.db.add(wf)
    env.db.commit()
    alert = {"alert_id": f"a{wf.id}", "title": "Intrusion", "severity": "high",
             "source": {"kind": "app", "name": "intrusion-detection"}, "camera_id": "cam3",
             "alert_type": "intrusion", "evidence": {}}

    async def go():
        ids = env.engine.start_from_alert(alert)
        await asyncio.gather(*env.engine.tasks)
        return ids
    (run_id,) = asyncio.run(go())
    env.db.expire_all()
    return run_id


def tap(user_id, data, chat=CHAT, update_id=7):
    return {"update_id": update_id, "callback_query": {
        "id": "cq1", "data": data, "from": {"id": user_id},
        "message": {"message_id": 55, "chat": {"id": int(chat)}, "text": "❓ Gate\nLet in?"}}}


class Bot:
    """A fake Bot API: getUpdates returns ``updates`` once; every call kept."""

    def __init__(self, updates):
        self.updates = list(updates)
        self.calls = []

    def __call__(self, request):
        method = str(request.url).rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": out})
        return httpx.Response(200, json={"ok": True, "result": True})

    def methods(self):
        return [m for m, _ in self.calls]


def poll(env, bot):
    poller = telegram.TelegramApprovals(env.engine)
    integ = env.db.query(Integration).filter_by(name="guards").one()

    async def go():
        n = await poller.poll_once(integ.id, transport=httpx.MockTransport(bot))
        await asyncio.gather(*env.engine.tasks)
        return n
    return asyncio.run(go()), poller


def approval(env):
    env.db.expire_all()
    return env.db.query(WorkflowApproval).one()


def path(env, run_id):
    env.db.expire_all()
    return [s.step_path for s in env.db.query(WorkflowRunStep).filter_by(run_id=run_id)
            .order_by(WorkflowRunStep.seq)]


# ── the question goes out ─────────────────────────────────────────────


def test_a_live_question_is_announced_and_test_runs_ask_nobody(env):
    start(env, state="test")
    assert env.asked == [] and env.db.query(WorkflowApproval).count() == 0
    start(env)
    assert env.asked == [approval(env).id]


def test_notify_sends_the_question_with_a_button_per_reply_to_approval_bots(env, monkeypatch):
    from services.integration_service import IntegrationService
    sent = []

    async def send(integ, text, **kw):
        sent.append((integ.name, text, kw.get("reply_markup")))
        return {"success": True}
    monkeypatch.setattr(IntegrationService, "send_telegram", staticmethod(send))
    start(env)
    a = approval(env)
    asyncio.run(telegram.notify(env.make, a.id))
    ((name, text, markup),) = sent           # not the alerts-only bot
    assert name == "guards" and text == "❓ Gate · gate\nSomeone at the gate. Let in?"
    assert markup == {"inline_keyboard": [[{"text": "Let in", "callback_data": f"a:{a.id}:0"}],
                                          [{"text": "Refuse", "callback_data": f"a:{a.id}:1"}]]}


def test_a_failing_hook_never_fails_the_run(env):
    async def boom(aid):
        raise RuntimeError("telegram down")
    env.engine.approval_hooks[:] = [boom]
    run_id = start(env)
    assert env.db.get(WorkflowRun, run_id).status == "waiting"


# ── taps come back ────────────────────────────────────────────────────


def test_a_linked_guard_answers_and_the_run_carries_on_as_them(env):
    run_id = start(env)
    a = approval(env)
    bot = Bot([tap(111, f"a:{a.id}:0")])
    n, poller = poll(env, bot)
    assert n == 1 and poller.offsets == {env.db.query(Integration).filter_by(
        name="guards").one().id: 8}
    a = approval(env)
    assert (a.state, a.reply, a.answered_by) == ("answered", "Let in", 2)
    assert path(env, run_id)[-1].endswith("Let in[0]")
    assert env.db.get(WorkflowRun, run_id).status == "done"
    assert bot.methods() == ["getUpdates", "answerCallbackQuery", "editMessageText"]
    assert bot.calls[1][1] == {"callback_query_id": "cq1", "text": "Let in (as guard1)"}
    assert bot.calls[2][1]["text"].endswith("→ Let in (as guard1)")


@pytest.mark.parametrize("who, data, chat, says", [
    (111, "a:{id}:0", "-999", "Not this chat."),
    (222, "a:{id}:0", CHAT, "Your Telegram account is not linked to an OpenNVR user."),
    (333, "a:{id}:0", CHAT, "Your OpenNVR user may not answer workflow questions."),
    (444, "a:{id}:0", CHAT, "Your OpenNVR user may not answer workflow questions."),
    (111, "a:{id}:9", CHAT, "Not one of the replies."),
    (111, "nonsense", CHAT, "Not an OpenNVR question."),
    (111, "a:9999:0", CHAT, "That question is gone."),
])
def test_a_tap_that_may_not_answer_is_refused_and_changes_nothing(env, who, data, chat, says):
    start(env)
    a = approval(env)
    bot = Bot([tap(who, data.format(id=a.id), chat=chat)])
    poll(env, bot)
    assert approval(env).state == "open"
    assert bot.methods() == ["getUpdates", "answerCallbackQuery"]
    assert bot.calls[1][1]["text"] == says


def test_a_late_tap_on_an_answered_question_says_so(env):
    start(env)
    a = approval(env)
    async def answer():
        assert env.engine.answer(a.id, "Refuse", 1)
        await asyncio.gather(*env.engine.tasks)
    asyncio.run(answer())
    bot = Bot([tap(111, f"a:{a.id}:0")])
    poll(env, bot)
    assert approval(env).reply == "Refuse"
    assert bot.calls[1][1]["text"] == "Already answered."


def test_the_answer_is_audited_as_coming_from_telegram(env):
    from models import AuditLog
    start(env)
    a = approval(env)
    poll(env, Bot([tap(111, f"a:{a.id}:1")]))
    row = env.db.query(AuditLog).filter_by(action="workflow.approval").one()
    assert row.user_id == 2
    details = row.details if isinstance(row.details, dict) else json.loads(row.details)
    assert details["via"] == "telegram" and details["reply"] == "Refuse"


# ── bits ──────────────────────────────────────────────────────────────


def test_approvers_accept_a_mapping_or_the_forms_text():
    assert telegram.approvers({"approvers": {111: "guard1"}}) == {"111": "guard1"}
    assert telegram.approvers({"approvers": "111 = guard1\n 222=sup , bad, =x"}) == {
        "111": "guard1", "222": "sup"}
    assert telegram.approvers({}) == {}


def test_reconcile_polls_exactly_the_approval_bots(env):
    poller = telegram.TelegramApprovals(env.engine)

    async def go():
        async def idle(iid):
            await asyncio.sleep(3600)
        poller._poll = idle
        poller.reconcile()
        first = set(poller.pollers)
        env.db.query(Integration).filter_by(name="guards").one().enabled = False
        env.db.commit()
        poller.reconcile()
        return first, set(poller.pollers)
    first, after = asyncio.run(go())
    guards = env.db.query(Integration).filter_by(name="guards").one().id
    assert first == {guards} and after == set()
