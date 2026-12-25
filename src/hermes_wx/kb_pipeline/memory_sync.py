"""WeChat Chat-to-KB Dynamic Memory Extraction Pipeline."""
from __future__ import annotations

import datetime
import re
from typing import Any

from .. import brain, config as _cfg, kb
from ..store import Store
from ..wechat import WeChatClient


def _safe_filename(chat: str) -> str:
    return re.sub(r"[^A-Za-z0-9._@-]+", "_", chat).strip("_") or "chat"


def _collect_messages(store: Store, wx: WeChatClient | None, chat: str, limit: int) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    if wx is not None:
        try:
            res = wx.recent_messages(chat, limit=limit)
            if res.get("ok") and res.get("messages"):
                for m in res["messages"]:
                    txt = (m.get("text") or "").strip()
                    if txt:
                        msgs.append({
                            "ts": int(m.get("ts") or 0),
                            "sender": "我" if m.get("mine") else (m.get("from_name") or m.get("from") or chat),
                            "text": txt,
                        })
        except Exception:
            pass
    if not msgs:
        evs = store.recent_events(limit=limit, chat=chat)
        for ev in reversed(evs):
            txt = (ev.get("text") or "").strip()
            if not txt or str(ev.get("action") or "").startswith("record-non-text"):
                continue
            msgs.append({
                "ts": int(ev.get("ts") or 0),
                "sender": "我" if ev.get("mine") else (ev.get("sender_name") or ev.get("sender") or chat),
                "text": txt,
            })
    return msgs


def _format_transcript(msgs: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for m in msgs:
        ts = m.get("ts") or 0
        tstr = datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "--:--"
        lines.append(f"[{tstr}] {m.get('sender') or '?'}: {m.get('text') or ''}")
    return "\n".join(lines)


def _deterministic_memory_md(chat: str, chat_name: str, transcript: str) -> str:
    label = f"{chat_name} ({chat})" if chat_name and chat_name != chat else chat
    return (
        f"# 微信对话记忆：{label}\n\n"
        f"## 近期对话记录摘要\n{transcript}\n"
    )


def sync_chat_memory(
    store: Store,
    cfg: dict[str, Any],
    wx: WeChatClient | None,
    chat: str,
    chat_name: str = "",
    limit: int = 40,
    collection: str = "memory",
    use_llm: bool = True,
) -> dict[str, Any]:
    chat_clean = (chat or "").strip()
    if not chat_clean:
        raise ValueError("缺 chat 参数")

    msgs = _collect_messages(store, wx, chat_clean, limit=limit)
    if not msgs:
        return {"ok": False, "error": f"会话 {chat_clean} 暂无可提炼的文本消息"}

    transcript = _format_transcript(msgs)
    label = f"{chat_name} ({chat_clean})" if chat_name and chat_name != chat_clean else chat_clean
    md_text = ""
    used_backend = "deterministic"

    if use_llm and ((cfg.get("brain") or {}).get("backend") or "hermes") != "local":
        mem_prompt = (
            f"请把以下微信聊天记录提炼为一份简洁、结构化的 Markdown 长期记忆文档，供后续个人知识库检索：\n"
            f"会话对象：{label}\n\n"
            f"要求严格按以下小节输出（没有内容的小节写「暂无」）：\n"
            f"# 微信对话记忆：{label}\n"
            f"## 身份与偏好\n"
            f"## 关键约定与待办\n"
            f"## 重要事实与背景\n\n"
            f"聊天记录：\n{transcript}"
        )
        # Run isolated one-shot extraction without polluting the per-chat reply session
        cfg_mem = {
            **cfg,
            "brain": {
                **(cfg.get("brain") or {}),
                "use_resume": False,
                "system_prompt": "你是主人的个人知识库记忆整理助手，只提炼聊天中的客观事实、约定、偏好与待办，不编造。",
            },
        }
        gen = brain.generate_reply(
            cfg_mem,
            chat=chat_clean,
            chat_name=chat_name,
            sender_name="",
            merged_text=mem_prompt,
            kb_hits=[],
            history_msgs=[],
            session_id="",
            profile="readonly",
        )
        if not gen.get("error") and (gen.get("text") or "").strip():
            md_text = gen["text"].strip()
            used_backend = gen.get("backend") or "llm"

    if not md_text:
        md_text = _deterministic_memory_md(chat_clean, chat_name, transcript)

    mem_dir = _cfg.data_dir() / "memories"
    mem_dir.mkdir(parents=True, exist_ok=True)
    mem_file = mem_dir / f"{_safe_filename(chat_clean)}.md"
    mem_file.write_text(md_text, encoding="utf-8")

    source_name = f"memory://{chat_clean}.md"
    ing = kb.ingest_inline(
        store,
        source_name=source_name,
        text=md_text,
        title=f"微信记忆: {label}",
        collection=collection,
        cfg=cfg,
        tags=["memory", chat_clean],
        doc_type="memory",
        force=True,
    )
    max_ts = max(int(m.get("ts") or 0) for m in msgs)
    store.set_sync_state(chat_clean, max_ts, collection, source_name)
    return {
        "ok": True,
        "chat": chat_clean,
        "collection": collection,
        "source": source_name,
        "file": str(mem_file),
        "messages_count": len(msgs),
        "extractor": used_backend,
        "memory_preview": md_text[:400],
        **ing,
    }
