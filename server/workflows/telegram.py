# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Answer Ask a person from Telegram (RFC #620).

A Telegram integration with ``approvals`` on is a place Ask a person
asks: when a live run reaches the step, the question goes to its chat
with one button per reply. Test runs ask nobody, as everywhere else.

**Taps come in by polling.** Each such bot long-polls ``getUpdates``
for button taps, so the box only ever connects out: no open port, no
public URL. One poller per integration, started and stopped as
integrations are added, switched or removed.

**A tap is an approval, checked like one.** It counts only when it
comes from the integration's own chat and from a Telegram account the
integration links to an OpenNVR user (``approvers``: Telegram user id
to username), and that user is active, holds ``workflows.approve`` and
may see the run's camera: the same rules as answering in the app. The
run then carries on as that person, and the answer is audited with
``via: telegram``. Anything else is refused on the tap itself, and
nothing about the approval is said to an unlinked account.

A question answered elsewhere (in the app, or by its timeout) keeps its
buttons in the chat; a late tap is told it is already answered.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.orm import Session

from models import Integration, User, Workflow, WorkflowApproval, WorkflowRun

log = logging.getLogger(__name__)

#: ``getUpdates`` waits this long for a tap before answering empty.
POLL_SECONDS = 25
#: How often the set of approval bots is looked at again.
RECONCILE_SECONDS = 30
CALLBACK_PREFIX = "a"


def _type(i: Integration) -> str:
    return str(getattr(i.type, "value", i.type))


def approval_integrations(db: Session) -> list[Integration]:
    """The enabled Telegram integrations Ask a person asks in."""
    return [i for i in db.query(Integration).filter(Integration.enabled.is_(True)).all()
            if _type(i) == "telegram" and (i.config or {}).get("approvals")]


def approvers(config: dict[str, Any]) -> dict[str, str]:
    """``approvers`` as ``{telegram user id: username}``. Accepts a mapping,
    or the form's text: one ``123456789 = guard1`` per line or comma."""
    raw = config.get("approvers") or {}
    if isinstance(raw, dict):
        return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(v).strip()}
    out = {}
    for part in str(raw).replace(",", "\n").splitlines():
        tid, sep, name = part.partition("=")
        if sep and tid.strip() and name.strip():
            out[tid.strip()] = name.strip()
    return out


def callback_data(approval_id: int, index: int) -> str:
    return f"{CALLBACK_PREFIX}:{approval_id}:{index}"


def parse_callback(data: str) -> tuple[int, int] | None:
    parts = str(data or "").split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX:
        return None
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        return None


def question_text(db: Session, approval: WorkflowApproval) -> str:
    run = db.get(WorkflowRun, approval.run_id)
    wf = db.get(Workflow, run.workflow_id) if run and run.workflow_id else None
    camera = (run.trigger or {}).get("camera") if run else None
    head = f"{wf.name if wf else 'Workflow'}" + (f" · {camera}" if camera else "")
    return f"❓ {head}\n{approval.question}"


async def notify(session_factory, approval_id: int) -> None:
    """Send a new question to every approval bot, with its reply buttons."""
    from services.integration_service import IntegrationService

    db = session_factory()
    try:
        approval = db.get(WorkflowApproval, approval_id)
        if approval is None or approval.state != "open":
            return
        text = question_text(db, approval)
        markup = {"inline_keyboard": [[{"text": str(r)[:40],
                                        "callback_data": callback_data(approval.id, k)}]
                                      for k, r in enumerate(approval.replies or [])]}
        targets = approval_integrations(db)
    finally:
        db.close()
    for integ in targets:
        out = await IntegrationService.send_telegram(integ, text, reply_markup=markup)
        if not out.get("success"):
            log.warning("workflow approval %s to Telegram integration %s: %s",
                        approval_id, integ.id, out.get("message"))


async def handle_tap(engine, integration: Integration,
                     query: dict[str, Any]) -> tuple[bool, str]:
    """One button tap: check it, answer the approval, and say what happened.
    ``(answered, text shown to the person who tapped)``."""
    from core.permissions import user_has_permission
    from routers.approvals import _may_see_run_camera
    from services.audit_service import write_audit_log

    message = query.get("message") or {}
    chat = str((message.get("chat") or {}).get("id", ""))
    if chat != str((integration.config or {}).get("chat_id", "")):
        return False, "Not this chat."
    parsed = parse_callback(query.get("data"))
    if parsed is None:
        return False, "Not an OpenNVR question."
    tid = str((query.get("from") or {}).get("id", ""))
    username = approvers(integration.config or {}).get(tid)
    if not username:
        return False, "Your Telegram account is not linked to an OpenNVR user."
    approval_id, index = parsed
    db = engine.session()
    try:
        user = db.query(User).filter(User.username == username).first()
        if user is None or not user.is_active or not user_has_permission(
                user, "workflows.approve"):
            return False, "Your OpenNVR user may not answer workflow questions."
        approval = db.get(WorkflowApproval, approval_id)
        if approval is None:
            return False, "That question is gone."
        if not _may_see_run_camera(db, user, db.get(WorkflowRun, approval.run_id)):
            return False, "Not permitted for this camera."
        if approval.state != "open":
            return False, f"Already {approval.state.replace('_', ' ')}."
        replies = list(approval.replies or [])
        if not 0 <= index < len(replies):
            return False, "Not one of the replies."
        reply = replies[index]
        if not engine.answer(approval.id, reply, user.id):
            return False, "Already answered."
        write_audit_log(db, action="workflow.approval", user_id=user.id,
                        entity_type="workflow_approval", entity_id=approval.id,
                        details={"run": approval.run_id, "reply": reply, "via": "telegram",
                                 "telegram_user": tid})
        return True, f"{reply} (as {user.username})"
    finally:
        db.close()


class TelegramApprovals:
    """The pollers: one per approval bot, reconciled every half minute."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.offsets: dict[int, int] = {}
        self.pollers: dict[int, asyncio.Task] = {}

    async def run(self) -> None:
        while True:
            try:
                self.reconcile()
            except Exception:   # a bad row must not stop the next look
                log.warning("telegram approvals: reconcile failed", exc_info=True)
            await asyncio.sleep(RECONCILE_SECONDS)

    def reconcile(self) -> None:
        db = self.engine.session()
        try:
            wanted = {i.id for i in approval_integrations(db)}
        finally:
            db.close()
        for iid in list(self.pollers):
            if iid not in wanted or self.pollers[iid].done():
                self.pollers.pop(iid).cancel()
        for iid in wanted - set(self.pollers):
            self.pollers[iid] = asyncio.get_running_loop().create_task(self._poll(iid))

    async def _poll(self, integration_id: int) -> None:
        while True:
            try:
                await self.poll_once(integration_id, timeout=POLL_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("telegram approvals: integration %s poll failed", integration_id,
                            exc_info=True)
                await asyncio.sleep(10)

    async def poll_once(self, integration_id: int, *, timeout: int = 0,
                        transport=None) -> int:
        """One ``getUpdates``: every tap answered. Returns how many."""
        from services.integration_service import IntegrationService

        db = self.engine.session()
        try:
            integ = db.get(Integration, integration_id)
            if integ is None:
                return 0
            db.expunge(integ)
        finally:
            db.close()
        body = {"timeout": timeout, "allowed_updates": ["callback_query"]}
        if integration_id in self.offsets:
            body["offset"] = self.offsets[integration_id]
        got = await IntegrationService._telegram(integ, "getUpdates", body, transport=transport,
                                                 timeout=timeout + 10)
        if not got["success"]:
            log.warning("telegram approvals: integration %s: %s", integration_id,
                        got["message"])
            await asyncio.sleep(10)
            return 0
        handled = 0
        for update in got.get("result") or []:
            self.offsets[integration_id] = int(update["update_id"]) + 1
            query = update.get("callback_query")
            if not query:
                continue
            answered, said = await handle_tap(self.engine, integ, query)
            handled += 1
            await IntegrationService._telegram(
                integ, "answerCallbackQuery",
                {"callback_query_id": query.get("id"), "text": said[:200]}, transport=transport)
            message = query.get("message") or {}
            if answered and message.get("message_id"):   # say who answered; drop the buttons
                await IntegrationService._telegram(integ, "editMessageText", {
                    "chat_id": (message.get("chat") or {}).get("id"),
                    "message_id": message["message_id"],
                    "text": f"{message.get('text') or ''}\n→ {said}"[:4096]}, transport=transport)
        return handled
