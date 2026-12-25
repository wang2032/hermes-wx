"""Core message ingestion, HMAC verification, debounce aggregation, per-chat lock, policy & rate-limit engine."""
from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from typing import Any

from . import brain, kb
from .kb_pipeline import mood_analyzer, social_digest
from .store import Store
from .wechat import WeChatClient


def verify_signature(raw_body: bytes, sig_header: str, secret: str) -> bool:
    if not secret:
        return True
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (sig_header or "").strip())


def _extract_image_md5(ev: dict[str, Any]) -> str:
    if ev.get("md5"):
        return str(ev["md5"]).strip()
    raw = f"{ev.get('text') or ''}\n{ev.get('raw_content') or ''}"
    for pat in (r'\bmd5=["\']([0-9a-fA-F]{32})["\']', r'\bcdnthumbmd5=["\']([0-9a-fA-F]{32})["\']'):
        m = re.search(pat, raw)
        if m:
            return m.group(1).lower()
    return ""


def split_human_bubbles(text: str, max_bubbles: int = 3) -> list[str]:
    """Split a casual WeChat reply into 1-3 short natural bubbles (like real typing)."""
    s = (text or "").strip()
    if not s:
        return []
    if len(s) <= 18 and "\n" not in s:
        return [s]

    raw_lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    parts: list[str] = []
    for ln in raw_lines:
        if len(ln) <= 32:
            parts.append(ln)
            continue
        segs = re.split(r"(?<=[。！？!?~～])\s*", ln)
        buf = ""
        for seg in segs:
            seg = seg.strip()
            if not seg:
                continue
            if buf and len(buf) + len(seg) > 36:
                parts.append(buf)
                buf = seg
            else:
                buf = f"{buf} {seg}".strip() if buf else seg
        if buf:
            parts.append(buf)

    if len(parts) > max_bubbles:
        head = parts[: max_bubbles - 1]
        tail = "\n".join(parts[max_bubbles - 1 :])
        parts = head + [tail]

    cleaned: list[str] = []
    for p in parts:
        p = p.strip()
        if p.endswith("。") and len(p) <= 36 and p.count("。") == 1:
            p = p[:-1].strip()
        if p:
            cleaned.append(p)
    return cleaned or [s]


def split_message_chunks(text: str, max_chars: int = 1800) -> list[str]:
    """Split a long reply on paragraph boundaries (dsh-telegram renderer pattern)."""
    clean = (text or "").strip()
    if not clean:
        return []
    limit = max(200, int(max_chars or 1800))
    if len(clean) <= limit:
        return [clean]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    chunks: list[str] = []
    acc = ""
    for para in paragraphs:
        if len(para) > limit:
            if acc:
                chunks.append(acc)
                acc = ""
            for i in range(0, len(para), limit):
                chunks.append(para[i : i + limit])
            continue
        candidate = f"{acc}\n\n{para}" if acc else para
        if len(candidate) <= limit:
            acc = candidate
        else:
            if acc:
                chunks.append(acc)
            acc = para
    if acc:
        chunks.append(acc)
    return chunks or [clean]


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
        self._chat_locks_guard = threading.Lock()
        self._chat_locks: dict[str, threading.Lock] = {}

    def _get_chat_lock(self, chat: str) -> threading.Lock:
        with self._chat_locks_guard:
            lk = self._chat_locks.get(chat)
            if lk is None:
                lk = threading.Lock()
                self._chat_locks[chat] = lk
            return lk

    def _lookup_policy(self, chat: str, sender: str = "") -> dict[str, Any] | None:
        if sender and sender != chat:
            p = self.store.get_policy(f"{chat}/{sender}")
            if p:
                return p
        return self.store.get_policy(chat)

    def resolve_mode(self, chat: str, sender: str = "") -> str:
        p = self._lookup_policy(chat, sender)
        if p and p.get("mode") in ("ignore", "draft", "auto"):
            return p["mode"]
        if chat.endswith("@chatroom"):
            return self.cfg.get("default_group_mode", "ignore")
        return self.cfg.get("default_dm_mode", "draft")

    def resolve_collections(self, chat: str, sender: str = "") -> list[str]:
        if sender and sender != chat:
            ps = self.store.get_policy(f"{chat}/{sender}")
            if ps and ps.get("kb_collections"):
                return list(ps["kb_collections"])
        pc = self.store.get_policy(chat)
        if pc and pc.get("kb_collections"):
            return list(pc["kb_collections"])
        kb_cfg = self.cfg.get("kb") or {}
        if chat.endswith("@chatroom"):
            return list(kb_cfg.get("default_group_collections") or [])
        return list(kb_cfg.get("default_dm_collections") or [])

    def resolve_profile(self, chat: str, sender: str = "") -> str:
        p = self._lookup_policy(chat, sender)
        if p and p.get("profile") in ("readonly", "assistant"):
            return p["profile"]
        control_chats = set(self.cfg.get("control_chats") or ["filehelper"])
        if chat in control_chats:
            return "assistant"
        return "readonly"

    def resolve_skills(self, chat: str, sender: str = "") -> str:
        if sender and sender != chat:
            ps = self.store.get_policy(f"{chat}/{sender}")
            if ps and (ps.get("skills") or "").strip():
                return str(ps["skills"]).strip()
        pc = self.store.get_policy(chat)
        if pc and (pc.get("skills") or "").strip():
            return str(pc["skills"]).strip()
        bcfg = self.cfg.get("brain") or {}
        key = "default_group_skills" if chat.endswith("@chatroom") else "default_dm_skills"
        return ((bcfg.get(key) or "") or (bcfg.get("hermes_skills") or "")).strip()

    def resolve_persona_prompt(self, chat: str, sender: str = "") -> str:
        parts: list[str] = []
        pc = self.store.get_policy(chat)
        if pc and (pc.get("persona_prompt") or "").strip():
            parts.append(str(pc["persona_prompt"]).strip())
        if sender and sender != chat:
            ps = self.store.get_policy(f"{chat}/{sender}")
            if ps and (ps.get("persona_prompt") or "").strip():
                sp = str(ps["persona_prompt"]).strip()
                if sp not in parts:
                    parts.append(sp)
        return "\n".join(parts)

    def _send_outbound(self, chat: str, text: str, dry: bool = False) -> dict[str, Any]:
        send_mode = (self.cfg.get("send_mode") or "full").strip().lower()
        max_chars = int(self.cfg.get("max_message_chars") or 1800)
        if len(text) > max_chars or send_mode == "chunked":
            parts = split_message_chunks(text, max_chars=max_chars)
        elif send_mode == "human":
            parts = split_human_bubbles(text, max_bubbles=3)
        else:
            parts = [text]

        results = []
        for idx, part in enumerate(parts):
            if idx > 0 and send_mode == "human" and not dry and self.cfg.get("human_typing_delay", True):
                time.sleep(min(1.5, 0.35 + len(part) * 0.03))
            res = self.wx.send_text(chat, part, via="core", dry=dry)
            results.append(res)
            if not res.get("ok"):
                return {**res, "chunks": len(parts), "sent_chunks": idx, "results": results}
        last = dict(results[-1]) if results else {"ok": False, "error": "empty"}
        if len(parts) > 1:
            last["chunks"] = len(parts)
            last["results"] = results
        return last

    def _notify_control_draft(self, draft: dict[str, Any]):
        if not self.cfg.get("notify_control_chat", False):
            return
        control_chats = self.cfg.get("control_chats") or ["filehelper"]
        target = control_chats[0] if control_chats else ""
        if not target or draft.get("chat") in control_chats:
            return
        who = draft.get("chat_name") or draft.get("chat")
        msg = (
            f"[Hermes-WX] 新草稿 #{draft['id']} 来自 {who}\n"
            f"问: {(draft.get('trigger_text') or '')[:80]}\n"
            f"拟回: {(draft.get('reply_text') or '')[:160]}\n"
            f"回复「批准 {draft['id']}」「拒绝 {draft['id']}」或「改 {draft['id']}: 新文案」"
        )
        try:
            self.wx.send_text(target, msg, via="core", dry=False)
        except Exception:
            pass

    def _try_remote_control(self, chat: str, text: str) -> str | None:
        """Handle explicit owner commands from control chats (e.g., filehelper)."""
        t = (text or "").strip()
        if not t or t.startswith("[Hermes-WX]"):
            return None

        if t in ("草稿", "/drafts", "drafts"):
            pending = self.store.list_drafts(status="pending", limit=5)
            if not pending:
                msg = "[Hermes-WX] 当前无待审批草稿。"
            else:
                lines = ["[Hermes-WX] 待审批草稿："]
                for d in pending:
                    lines.append(
                        f"#{d['id']} [{d.get('chat_name') or d['chat']}] "
                        f"问:{(d.get('trigger_text') or '')[:24]} -> 答:{(d.get('reply_text') or '')[:40]}"
                    )
                msg = "\n".join(lines)
            self.wx.send_text(chat, msg, via="core", dry=False)
            return "remote-cmd:drafts"

        m_app = re.match(r"^(?:批准|approve)\s*#?(\d+)$", t, re.IGNORECASE)
        if m_app:
            did = int(m_app.group(1))
            res = self.approve_draft(did, dry=False)
            msg = f"[Hermes-WX] #{did} 已发送。" if res.get("ok") else f"[Hermes-WX] #{did} 发送失败: {res.get('error') or res.get('send')}"
            self.wx.send_text(chat, msg, via="core", dry=False)
            return f"remote-cmd:approve:{did}"

        m_rej = re.match(r"^(?:拒绝|reject)\s*#?(\d+)$", t, re.IGNORECASE)
        if m_rej:
            did = int(m_rej.group(1))
            res = self.reject_draft(did)
            msg = f"[Hermes-WX] #{did} 已拒绝。" if res.get("ok") else f"[Hermes-WX] #{did} 操作失败: {res.get('error')}"
            self.wx.send_text(chat, msg, via="core", dry=False)
            return f"remote-cmd:reject:{did}"

        m_edit = re.match(r"^(?:改|edit)\s*#?(\d+)\s*[:：]\s*(.+)$", t, re.IGNORECASE | re.DOTALL)
        if m_edit:
            did = int(m_edit.group(1))
            new_txt = m_edit.group(2).strip()
            res = self.approve_draft(did, edited_text=new_txt, dry=False)
            msg = f"[Hermes-WX] #{did} 已按修改文案发送。" if res.get("ok") else f"[Hermes-WX] #{did} 发送失败: {res.get('error')}"
            self.wx.send_text(chat, msg, via="core", dry=False)
            return f"remote-cmd:edit:{did}"

        m_tapp = re.match(r"^(?:放行|批准操作|allow)\s*#?A?(\d+)$", t, re.IGNORECASE)
        if m_tapp:
            aid = int(m_tapp.group(1))
            res = self.resolve_tool_approval(aid, approved=True, note="remote:filehelper")
            msg = f"[Hermes-WX] 高危动作 #A{aid} 已放行。" if res.get("ok") else f"[Hermes-WX] #A{aid} 不存在。"
            self.wx.send_text(chat, msg, via="core", dry=False)
            return f"remote-cmd:allow-tool:{aid}"

        m_trej = re.match(r"^(?:拦截|拒绝操作|deny)\s*#?A?(\d+)$", t, re.IGNORECASE)
        if m_trej:
            aid = int(m_trej.group(1))
            res = self.resolve_tool_approval(aid, approved=False, note="remote:filehelper")
            msg = f"[Hermes-WX] 高危动作 #A{aid} 已拦截。" if res.get("ok") else f"[Hermes-WX] #A{aid} 不存在。"
            self.wx.send_text(chat, msg, via="core", dry=False)
            return f"remote-cmd:deny-tool:{aid}"

        m_rst = re.match(r"^/reset(?:\s+(\S+))?$", t, re.IGNORECASE)
        if m_rst:
            target = (m_rst.group(1) or chat).strip()
            self.store.delete_session(target)
            self.wx.send_text(chat, f"[Hermes-WX] 已重置会话上下文: {target}", via="core", dry=False)
            return f"remote-cmd:reset:{target}"

        if t in ("简报", "今日简报", "/digest", "digest"):
            dig = social_digest.generate_daily_digest(self.store, self.cfg, days=1, use_llm=True)
            self.wx.send_text(chat, dig["brief_markdown"][:1600], via="core", dry=False)
            return "remote-cmd:digest"

        m_rec = re.match(r"^(?:谁说过|回忆|搜索聊天)\s*[:：]?\s*(.+)$", t, re.IGNORECASE)
        if m_rec:
            q = m_rec.group(1).strip()
            rec = social_digest.answer_recall_query(self.store, self.cfg, q, use_llm=True)
            self.wx.send_text(chat, f"[Hermes-WX 回忆]\n{rec['answer'][:1500]}", via="core", dry=False)
            return f"remote-cmd:recall:{q[:24]}"

        return None

    def ingest_webhook(self, ev: dict[str, Any], event_header: str = "message") -> dict[str, Any]:
        ev_type = ev.get("type") or event_header
        if ev_type == "test" or event_header == "test":
            self.store.record_event({**ev, "kind": "test"}, action="webhook-test")
            return {"ok": True, "action": "test-ack"}

        chat = (ev.get("chat") or ev.get("from_user") or "").strip()
        if not chat:
            return {"ok": True, "action": "skip-empty-chat"}

        dedup_id = ev.get("new_msg_id") or ev.get("msg_id") or f"{ev.get('ts')}:{ev.get('seq')}:{ev.get('text')}"
        ev_key = f"{chat}:{dedup_id}"
        if not self.store.mark_seen(ev_key, chat):
            return {"ok": True, "action": "duplicate"}

        control_chats = set(self.cfg.get("control_chats") or ["filehelper"])
        if (
            ev.get("mine")
            and self.cfg.get("enable_remote_control", True)
            and chat in control_chats
            and int(ev.get("msg_type") or 1) == 1
        ):
            cmd_action = self._try_remote_control(chat, ev.get("text") or "")
            if cmd_action:
                self.store.record_event(ev, action=cmd_action)
                return {"ok": True, "action": cmd_action}

        if ev.get("mine"):
            self.store.record_event(ev, action="ignore-mine")
            return {"ok": True, "action": "ignore-mine"}
        if self.cfg.get("ignore_official", True) and chat.startswith("gh_"):
            self.store.record_event(ev, action="ignore-official")
            return {"ok": True, "action": "ignore-official"}
        if self.cfg.get("ignore_system", True) and chat in ("newsapp", "weixin", "brandsessionholder"):
            self.store.record_event(ev, action="ignore-system")
            return {"ok": True, "action": "ignore-system"}

        msg_type = int(ev.get("msg_type") or 1)
        text = (ev.get("text") or "").strip()
        sender = (ev.get("sender") or "").strip()
        is_image = msg_type == 3 and bool(self.cfg.get("enable_image_vision", True))

        if msg_type != 1 and not is_image:
            self.store.record_event(ev, action="record-non-text")
            return {"ok": True, "action": "record-non-text"}
        if msg_type == 1 and not text:
            self.store.record_event(ev, action="record-non-text")
            return {"ok": True, "action": "record-non-text"}

        mode = self.resolve_mode(chat, sender=sender)
        self.store.record_event(ev, action=f"enqueue:{mode}")
        try:
            mood_analyzer.record_realtime_mood(self.store, ev)
        except Exception:
            pass
        if mode == "ignore":
            return {"ok": True, "action": "ignored"}

        self._enqueue_debounce(chat, ev)
        return {"ok": True, "action": f"buffered:{mode}"}

    def _enqueue_debounce(self, chat: str, ev: dict[str, Any]):
        raw_dm = self.cfg.get("debounce_sec")
        dm_delay = float(3.5 if raw_dm is None else raw_dm)
        if dm_delay == 0:
            delay = 0.0
        elif chat.endswith("@chatroom"):
            raw_grp = self.cfg.get("group_debounce_sec")
            delay = float(6.0 if raw_grp is None else raw_grp)
        else:
            delay = dm_delay
        sender = (ev.get("sender") or "").strip()
        buf_key = f"{chat}/{sender}" if (chat.endswith("@chatroom") and sender) else chat
        msg_type = int(ev.get("msg_type") or 1)
        with self._buf_lock:
            old_t = self._timers.pop(buf_key, None)
            if old_t:
                old_t.cancel()
            slot = self._buffers.setdefault(
                buf_key,
                {
                    "chat": chat,
                    "chat_name": ev.get("chat_name") or "",
                    "sender": sender,
                    "sender_name": ev.get("sender_name") or "",
                    "texts": [],
                    "items": [],
                },
            )
            if ev.get("chat_name"):
                slot["chat_name"] = ev["chat_name"]
            if sender:
                slot["sender"] = sender
            if ev.get("sender_name"):
                slot["sender_name"] = ev["sender_name"]

            if msg_type == 3:
                slot["items"].append({
                    "type": "image",
                    "md5": _extract_image_md5(ev),
                    "path": ev.get("media_path") or "",
                })
            else:
                txt = (ev.get("text") or "").strip()
                if txt:
                    slot["texts"].append(txt)
                    slot["items"].append({"type": "text", "text": txt})

            if delay <= 0:
                self._buffers.pop(buf_key, None)
                self._process_turn(slot)
                return

            t = threading.Timer(delay, self._flush_chat, args=(buf_key,))
            t.daemon = True
            self._timers[buf_key] = t
            t.start()

    def _flush_chat(self, buf_key: str):
        with self._buf_lock:
            self._timers.pop(buf_key, None)
            slot = self._buffers.pop(buf_key, None)
        if slot:
            self._process_turn(slot)

    def _process_turn(self, slot: dict[str, Any], force_dry: bool = False) -> dict[str, Any]:
        chat = slot["chat"]
        with self._get_chat_lock(chat):
            return self._process_turn_locked(slot, force_dry=force_dry)

    def _decode_and_describe_image(self, item: dict[str, Any], context_hint: str = "") -> tuple[str, bool, str]:
        md5 = (item.get("md5") or "").strip()
        mpath = (item.get("path") or "").strip()
        if not md5 and not mpath:
            return "[对方发送了一张图片（无 md5 索引）]", False, "missing md5"

        dec: dict[str, Any] = {}
        for wait in (0.0, 0.8, 1.5):
            if wait > 0:
                time.sleep(wait)
            try:
                dec = self.wx.decode_media(md5=md5, path=mpath, kind="image", return_b64=True)
                if dec.get("ok") and dec.get("output_b64"):
                    break
            except Exception as e:
                dec = {"ok": False, "error": str(e)}

        if not dec.get("ok") or not dec.get("output_b64"):
            err = str(dec.get("error") or "decode failed")
            return f"[对方发送了一张图片（暂未解密到本地原图：{err[:80]}）]", False, err

        vis = brain.describe_image(
            self.cfg,
            b64_data=str(dec["output_b64"]),
            mime=str(dec.get("mime") or "image/jpeg"),
            context_hint=context_hint,
        )
        if vis.get("ok") and vis.get("text"):
            return f"[对方发送了一张图片，画面内容：{vis['text']}]", True, ""
        return "[对方发送了一张图片（视觉识别未配置或失败）]", False, str(vis.get("error") or "vision failed")

    def _process_turn_locked(self, slot: dict[str, Any], force_dry: bool = False) -> dict[str, Any]:
        chat = slot["chat"]
        chat_name = slot.get("chat_name") or ""
        sender = (slot.get("sender") or "").strip()
        sender_name = slot.get("sender_name") or ""

        items = slot.get("items") or [{"type": "text", "text": t} for t in (slot.get("texts") or []) if t]
        text_hints = " ".join(it.get("text") or "" for it in items if it.get("type") == "text").strip()
        parts: list[str] = []
        image_ok_count = 0
        image_fail_count = 0
        image_errors: list[str] = []
        for it in items:
            if it.get("type") == "image":
                desc, ok, img_err = self._decode_and_describe_image(it, context_hint=text_hints)
                parts.append(desc)
                if ok:
                    image_ok_count += 1
                else:
                    image_fail_count += 1
                    if img_err:
                        image_errors.append(img_err)
            elif it.get("text"):
                parts.append(str(it["text"]).strip())

        merged_text = "\n".join(p for p in parts if p).strip()
        if not merged_text:
            return {"ok": False, "reason": "empty"}

        mode = self.resolve_mode(chat, sender=sender)
        if mode == "ignore" and not force_dry:
            return {"ok": True, "action": "ignored"}

        collections = self.resolve_collections(chat, sender=sender)
        profile = self.resolve_profile(chat, sender=sender)
        skills = self.resolve_skills(chat, sender=sender)
        persona_prompt = self.resolve_persona_prompt(chat, sender=sender)
        mood_hint = (
            mood_analyzer.build_mood_context_hint(self.store, chat, sender=sender)
            if self.cfg.get("enable_mood_context", True)
            else ""
        )

        kb_res = kb.search_with_meta(
            self.store, merged_text, top_k=4, collections=collections, cfg=self.cfg
        )
        kb_hits = kb_res["hits"]

        hist_msgs: list[dict[str, Any]] = []
        try:
            hm = self.wx.recent_messages(chat, limit=15)
            if hm.get("ok"):
                hist_msgs = hm.get("messages") or []
        except Exception:
            pass

        sess_rec = self.store.get_session(chat)
        prev_sid = (sess_rec or {}).get("hermes_session_id") or ""

        gen = brain.generate_reply(
            self.cfg,
            chat,
            chat_name,
            sender_name,
            merged_text,
            kb_hits,
            hist_msgs,
            session_id=prev_sid,
            profile=profile,
            skills=skills,
            persona_prompt=persona_prompt,
            mood_hint=mood_hint,
        )
        reply_text = (gen.get("text") or "").strip()
        backend = gen.get("backend") or ""
        new_sid = gen.get("session_id") or ""
        if new_sid:
            self.store.set_session(chat, new_sid, backend=backend)

        trace = {
            "session_id": new_sid,
            "tool_calls": gen.get("tool_calls") or [],
            "tokens": gen.get("tokens") or {},
            "duration_ms": int(gen.get("duration_ms") or 0),
            "error": gen.get("error") or "",
            "kb_backend": kb_res.get("backend") or "local",
            "kb_error": kb_res.get("error") or "",
            "collections": collections,
            "profile": profile,
            "skills": skills,
            "persona_prompt": persona_prompt,
            "images": {"decoded": image_ok_count, "failed": image_fail_count, "errors": image_errors},
            "dry": bool(force_dry),
        }

        # Context-aware smart silence: if Hermes judges no reply is needed (or pure failed-image without text), skip cleanly
        if self.cfg.get("smart_silence", True) and brain.is_no_reply(reply_text):
            self.store.record_run(
                chat=chat,
                draft_id=0,
                backend=backend,
                session_id=new_sid,
                trigger_text=merged_text,
                reply_text="[NO_REPLY]",
                tool_calls=trace["tool_calls"],
                tokens=trace["tokens"],
                duration_ms=trace["duration_ms"],
                error=trace["error"],
            )
            self.store.record_event(
                {"chat": chat, "chat_name": chat_name, "sender": sender, "sender_name": sender_name, "text": merged_text},
                action="skip:no_reply",
            )
            return {"ok": True, "action": "no_reply", "reply_text": "[NO_REPLY]", "trace": trace}

        is_fallback = bool(gen.get("error")) or "(fallback)" in backend or (image_fail_count > 0 and image_ok_count == 0)
        status = "pending"
        send_result: dict[str, Any] | None = None
        if mode == "auto" and reply_text and not force_dry and not is_fallback:
            last_ts, hour_cnt = self.store.send_stats(chat)
            now = int(time.time())
            min_gap = int(self.cfg.get("min_gap_sec") or 30)
            max_hour = int(self.cfg.get("max_per_hour") or 30)
            if (now - last_ts) >= min_gap and hour_cnt < max_hour:
                res = self._send_outbound(chat, reply_text, dry=False)
                send_result = res
                if res.get("ok"):
                    self.store.record_send(chat)
                    status = "auto_sent"

        draft = self.store.create_draft(
            chat=chat,
            chat_name=chat_name,
            sender_name=sender_name,
            trigger_text=merged_text,
            reply_text=reply_text,
            kb_refs=kb_hits,
            backend=backend,
            status=status,
            send_result=send_result,
            trace=trace,
        )
        self.store.record_run(
            chat=chat,
            draft_id=draft["id"],
            backend=backend,
            session_id=new_sid,
            trigger_text=merged_text,
            reply_text=reply_text,
            tool_calls=trace["tool_calls"],
            tokens=trace["tokens"],
            duration_ms=trace["duration_ms"],
            error=trace["error"],
        )
        if status == "pending" and not force_dry:
            self._notify_control_draft(draft)
        return draft

    def approve_draft(self, draft_id: int, edited_text: str | None = None, dry: bool = False) -> dict[str, Any]:
        d = self.store.get_draft(draft_id)
        if not d:
            return {"ok": False, "error": f"draft {draft_id} 不存在"}
        text = (edited_text if edited_text is not None else d["reply_text"]).strip()
        if not text:
            return {"ok": False, "error": "回复内容不能为空"}
        res = self._send_outbound(d["chat"], text, dry=dry)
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

    def request_tool_approval(
        self, tool_name: str, args: dict[str, Any] | None = None, chat: str = "", reason: str = ""
    ) -> dict[str, Any]:
        rec = self.store.create_approval(tool_name, args=args, chat=chat, reason=reason)
        if self.cfg.get("notify_control_chat", False):
            control_chats = self.cfg.get("control_chats") or ["filehelper"]
            target = control_chats[0] if control_chats else ""
            if target:
                msg = (
                    f"[Hermes-WX] 高危工具审批 #A{rec['id']}: {tool_name}\n"
                    f"对象: {chat or '-'} | 原因: {reason or '-'}\n"
                    f"回复「放行 A{rec['id']}」或「拦截 A{rec['id']}」"
                )
                try:
                    self.wx.send_text(target, msg, via="core", dry=False)
                except Exception:
                    pass
        return rec

    def resolve_tool_approval(self, approval_id: int, approved: bool, note: str = "") -> dict[str, Any]:
        updated = self.store.resolve_approval(
            approval_id, status="approved" if approved else "rejected", note=note
        )
        if not updated:
            return {"ok": False, "error": f"approval {approval_id} 不存在"}
        return {"ok": True, "approval": updated}
