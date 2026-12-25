"""Core message ingestion, HMAC verification, debounce aggregation, policy & rate-limit engine."""
from __future__ import annotations

import hashlib
import hmac
import threading
import time
from typing import Any

from . import brain, kb
from .store import Store
from .wechat import WeChatClient


def verify_signature(raw_body: bytes, sig_header: str, secret: str) -> bool:
    if not secret:
        return True
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (sig_header or "").strip())


class AssistantEngine:
    def __init__(self, cfg: dict[str, Any], store: Store | None = None, wx: WeChatClient | None = None):
        self.cfg = cfg
        self.store = store or Store()
        self.wx = wx or WeChatClient(
            base_url=cfg.get("sendapi_url", "http://127.0.0.1:8779"),
            token=cfg.get("sendapi_token", ""),
        )
        self._buf_lock = threading.Lock()
        self._buffers: dict[str, dict[str, Any]] = {}
        self._timers: dict[str, threading.Timer] = {}

    def resolve_mode(self, chat: str) -> str:
        p = self.store.get_policy(chat)
        if p and p.get("mode") in ("ignore", "draft", "auto"):
            return p["mode"]
        if chat.endswith("@chatroom"):
            return self.cfg.get("default_group_mode", "ignore")
        return self.cfg.get("default_dm_mode", "draft")

    def ingest_webhook(self, ev: dict[str, Any], event_header: str = "message") -> dict[str, Any]:
        ev_type = ev.get("type") or event_header
        if ev_type == "test" or event_header == "test":
            self.store.record_event({**ev, "kind": "test"}, action="webhook-test")
            return {"ok": True, "action": "test-ack"}

        chat = (ev.get("chat") or ev.get("from_user") or "").strip()
        if not chat:
            return {"ok": True, "action": "skip-empty-chat"}

        # Idempotent dedup
        dedup_id = ev.get("new_msg_id") or ev.get("msg_id") or f"{ev.get('ts')}:{ev.get('seq')}:{ev.get('text')}"
        ev_key = f"{chat}:{dedup_id}"
        if not self.store.mark_seen(ev_key, chat):
            return {"ok": True, "action": "duplicate"}

        # Guardrails: never self-reply; optionally skip official & system accounts
        if ev.get("mine"):
            self.store.record_event(ev, action="ignore-mine")
            return {"ok": True, "action": "ignore-mine"}
        if self.cfg.get("ignore_official", True) and chat.startswith("gh_"):
            self.store.record_event(ev, action="ignore-official")
            return {"ok": True, "action": "ignore-official"}
        if self.cfg.get("ignore_system", True) and chat in ("newsapp", "weixin", "brandsessionholder"):
            self.store.record_event(ev, action="ignore-system")
            return {"ok": True, "action": "ignore-system"}

        text = (ev.get("text") or "").strip()
        if not text or int(ev.get("msg_type") or 1) != 1:
            self.store.record_event(ev, action="record-non-text")
            return {"ok": True, "action": "record-non-text"}

        mode = self.resolve_mode(chat)
        self.store.record_event(ev, action=f"enqueue:{mode}")
        if mode == "ignore":
            return {"ok": True, "action": "ignored"}

        self._enqueue_debounce(chat, ev)
        return {"ok": True, "action": f"buffered:{mode}"}

    def _enqueue_debounce(self, chat: str, ev: dict[str, Any]):
        delay = float(self.cfg.get("debounce_sec") or 3.5)
        with self._buf_lock:
            old_t = self._timers.pop(chat, None)
            if old_t:
                old_t.cancel()
            slot = self._buffers.setdefault(
                chat,
                {
                    "chat": chat,
                    "chat_name": ev.get("chat_name") or "",
                    "sender_name": ev.get("sender_name") or "",
                    "texts": [],
                },
            )
            if ev.get("chat_name"):
                slot["chat_name"] = ev["chat_name"]
            if ev.get("sender_name"):
                slot["sender_name"] = ev["sender_name"]
            slot["texts"].append(ev.get("text") or "")

            if delay <= 0:
                self._buffers.pop(chat, None)
                self._process_turn(slot)
                return

            t = threading.Timer(delay, self._flush_chat, args=(chat,))
            t.daemon = True
            self._timers[chat] = t
            t.start()

    def _flush_chat(self, chat: str):
        with self._buf_lock:
            self._timers.pop(chat, None)
            slot = self._buffers.pop(chat, None)
        if slot:
            self._process_turn(slot)

    def _process_turn(self, slot: dict[str, Any]) -> dict[str, Any]:
        chat = slot["chat"]
        chat_name = slot.get("chat_name") or ""
        sender_name = slot.get("sender_name") or ""
        merged_text = "\n".join(t for t in slot.get("texts") or [] if t).strip()
        if not merged_text:
            return {"ok": False, "reason": "empty"}

        mode = self.resolve_mode(chat)
        if mode == "ignore":
            return {"ok": True, "action": "ignored"}

        kb_hits = kb.search_kb(self.store, merged_text, top_k=4)
        hist_msgs: list[dict[str, Any]] = []
        try:
            hm = self.wx.recent_messages(chat, limit=10)
            if hm.get("ok"):
                hist_msgs = hm.get("messages") or []
        except Exception:
            pass

        gen = brain.generate_reply(
            self.cfg, chat, chat_name, sender_name, merged_text, kb_hits, hist_msgs
        )
        reply_text = (gen.get("text") or "").strip()
        backend = gen.get("backend") or ""

        if mode == "auto" and reply_text:
            last_ts, hour_cnt = self.store.send_stats(chat)
            now = int(time.time())
            min_gap = int(self.cfg.get("min_gap_sec") or 30)
            max_hour = int(self.cfg.get("max_per_hour") or 30)
            if (now - last_ts) >= min_gap and hour_cnt < max_hour:
                res = self.wx.send_text(chat, reply_text, via="core", dry=False)
                if res.get("ok"):
                    self.store.record_send(chat)
                    return self.store.create_draft(
                        chat=chat,
                        chat_name=chat_name,
                        sender_name=sender_name,
                        trigger_text=merged_text,
                        reply_text=reply_text,
                        kb_refs=kb_hits,
                        backend=backend,
                        status="auto_sent",
                        send_result=res,
                    )
                # Auto send failed -> downgrade safely to pending draft for human review
                return self.store.create_draft(
                    chat=chat,
                    chat_name=chat_name,
                    sender_name=sender_name,
                    trigger_text=merged_text,
                    reply_text=reply_text,
                    kb_refs=kb_hits,
                    backend=backend,
                    status="pending",
                    send_result=res,
                )

        return self.store.create_draft(
            chat=chat,
            chat_name=chat_name,
            sender_name=sender_name,
            trigger_text=merged_text,
            reply_text=reply_text,
            kb_refs=kb_hits,
            backend=backend,
            status="pending",
        )

    def approve_draft(self, draft_id: int, edited_text: str | None = None, dry: bool = False) -> dict[str, Any]:
        d = self.store.get_draft(draft_id)
        if not d:
            return {"ok": False, "error": f"draft {draft_id} 不存在"}
        text = (edited_text if edited_text is not None else d["reply_text"]).strip()
        if not text:
            return {"ok": False, "error": "回复内容不能为空"}
        res = self.wx.send_text(d["chat"], text, via="core", dry=dry)
        if not dry and res.get("ok"):
            self.store.record_send(d["chat"])
            updated = self.store.update_draft(draft_id, status="sent", reply_text=text, send_result=res)
        else:
            updated = self.store.update_draft(draft_id, reply_text=text, send_result=res)
        return {"ok": bool(res.get("ok")), "draft": updated, "send": res}

    def reject_draft(self, draft_id: int) -> dict[str, Any]:
        updated = self.store.update_draft(draft_id, status="rejected")
        if not updated:
            return {"ok": False, "error": f"draft {draft_id} 不存在"}
        return {"ok": True, "draft": updated}
