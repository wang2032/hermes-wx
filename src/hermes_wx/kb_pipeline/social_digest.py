"""Daily social digest, unanswered follow-ups, silence alerts, and fuzzy memory recall."""
from __future__ import annotations

import collections
import datetime
import time
from typing import Any

from .. import brain
from ..store import Store
from .mood_analyzer import analyze_message_mood, clean_wechat_text

_FOLLOWUP_CUES = (
    "?",
    "？",
    "吗",
    "发我",
    "发一下",
    "发给我",
    "记得",
    "确认",
    "什么时候",
    "几点",
    "在哪",
    "行不行",
    "方便吗",
    "有空",
    "帮我",
    "怎么",
    "收到请回",
)
_PROMISE_CUES = ("回头我", "一会儿发", "明天给", "晚点发", "我确认下", "等我一下", "下周")


def _day_str(ts: int) -> str:
    return datetime.datetime.fromtimestamp(int(ts or time.time())).strftime("%Y-%m-%d")


def compute_followups_and_drift(
    store: Store,
    days: int = 3,
    silent_days: int = 14,
) -> dict[str, Any]:
    """Deterministically extract unanswered messages/promises and quiet-contact drift alerts."""
    now = int(time.time())
    evs_recent = store.chat_events_window(days=max(1, days), limit=1200)
    by_chat: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in evs_recent:
        txt = clean_wechat_text(e.get("text") or "")
        if not txt or txt in ("[表情包]", "[图片]"):
            continue
        by_chat[e["chat"]].append({**e, "text": txt})

    followups: list[dict[str, Any]] = []
    active_summary: list[dict[str, Any]] = []

    for chat, items in by_chat.items():
        if not items:
            continue
        chat_name = next((x["chat_name"] for x in reversed(items) if x.get("chat_name")), "") or chat
        last_ev = items[-1]
        in_cnt = sum(1 for x in items if not x.get("mine"))
        out_cnt = sum(1 for x in items if x.get("mine"))
        active_summary.append({
            "chat": chat,
            "chat_name": chat_name,
            "total": len(items),
            "incoming": in_cnt,
            "outgoing": out_cnt,
            "last_ts": int(last_ev.get("ts") or 0),
            "last_text": (last_ev.get("text") or "")[:90],
        })

        # Unanswered incoming question/request (last incoming after last mine message)
        last_mine_idx = -1
        for idx, x in enumerate(items):
            if x.get("mine"):
                last_mine_idx = idx
        trailing_in = [x for x in items[last_mine_idx + 1 :] if not x.get("mine")]
        if trailing_in:
            combined = " ".join((x.get("text") or "").strip() for x in trailing_in[-3:])
            if any(c in combined for c in _FOLLOWUP_CUES):
                last_in = trailing_in[-1]
                sc = analyze_message_mood(combined, ts=int(last_in.get("ts") or now))
                followups.append({
                    "kind": "未回复询问",
                    "chat": chat,
                    "chat_name": chat_name,
                    "sender_name": last_in.get("sender_name") or chat_name,
                    "ts": int(last_in.get("ts") or 0),
                    "text": combined[:140],
                    "mood": sc["mood"],
                    "intent": sc["intent"],
                })

        # Check my recent outgoing promises that might need follow-through
        for x in reversed(items[-12:]):
            if x.get("mine") and any(p in (x.get("text") or "") for p in _PROMISE_CUES):
                followups.append({
                    "kind": "我方待办承诺",
                    "chat": chat,
                    "chat_name": chat_name,
                    "sender_name": "我",
                    "ts": int(x.get("ts") or 0),
                    "text": (x.get("text") or "")[:140],
                    "mood": "",
                    "intent": "待兑现",
                })
                break

    active_summary.sort(key=lambda x: x["last_ts"], reverse=True)
    followups.sort(key=lambda x: x["ts"], reverse=True)

    # Silence / drift alerts from full recent events history (last 90 days)
    evs_long = store.chat_events_window(days=90, limit=3000)
    hist_by_chat: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in evs_long:
        txt = clean_wechat_text(e.get("text") or "")
        if not txt:
            continue
        hist_by_chat[e["chat"]].append({**e, "text": txt})

    drift_alerts: list[dict[str, Any]] = []
    threshold_sec = max(1, int(silent_days)) * 86400
    for chat, items in hist_by_chat.items():
        if chat.endswith("@chatroom") or chat in ("filehelper",):
            continue
        if len(items) < 2:
            continue
        last_ts = int(items[-1].get("ts") or 0)
        gap_sec = now - last_ts
        if gap_sec >= threshold_sec:
            cname = next((x["chat_name"] for x in reversed(items) if x.get("chat_name")), "") or chat
            drift_alerts.append({
                "chat": chat,
                "chat_name": cname,
                "silent_days": round(gap_sec / 86400.0, 1),
                "total_msgs": len(items),
                "last_ts": last_ts,
                "last_text": (items[-1].get("text") or "")[:90],
                "icebreaker": f"好久没聊啦，最近{cname}那边忙啥呢？有空一起吃个饭~",
            })
    drift_alerts.sort(key=lambda x: (x["total_msgs"], x["silent_days"]), reverse=True)

    return {
        "active_chats": active_summary[:25],
        "followups": followups[:20],
        "drift_alerts": drift_alerts[:15],
    }


def generate_daily_digest(
    store: Store,
    cfg: dict[str, Any],
    day: str = "",
    days: int = 1,
    silent_days: int = 14,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Generate today's verifiable social brief + follow-ups + silence alerts."""
    eff_day = day or datetime.datetime.now().strftime("%Y-%m-%d")
    facts = compute_followups_and_drift(store, days=days, silent_days=silent_days)
    ov = store.mood_overview(day=eff_day)

    lines = [
        f"# 微信社交简报 ({eff_day})",
        f"- 活跃会话：{len(facts['active_chats'])} 个 | 今日情绪均值：{ov.get('avg_valence', 0)} | 承压预警：{ov.get('alert_chats', 0)} 个",
    ]
    if facts["followups"]:
        lines.append("\n## 待跟进事项")
        for f in facts["followups"][:8]:
            tstr = datetime.datetime.fromtimestamp(f["ts"]).strftime("%m-%d %H:%M") if f["ts"] else ""
            lines.append(f"- [{f['kind']}] {f['chat_name']} ({tstr}): {f['text']}")
    if facts["active_chats"]:
        lines.append("\n## 近期活跃会话")
        for a in facts["active_chats"][:8]:
            lines.append(f"- {a['chat_name']} (收{a['incoming']}/发{a['outgoing']}): {a['last_text']}")
    if facts["drift_alerts"]:
        lines.append("\n## 久未联系提醒")
        for d in facts["drift_alerts"][:5]:
            lines.append(f"- {d['chat_name']}（已静默 {d['silent_days']} 天，历史互动 {d['total_msgs']} 条）")
    brief_md = "\n".join(lines)
    extractor = "deterministic"

    if use_llm and facts["active_chats"] and ((cfg.get("brain") or {}).get("backend") or "hermes") != "local":
        prompt = (
            f"请基于以下程序核查过的微信聊天统计与片段（不要编造任何未出现的人名或事实），"
            f"输出一份简洁易读的**今日社交简报**（150~260字）：重点提示①谁的情绪/状态需要注意、②哪几件待跟进事项优先处理、③重点人群动态。\n\n{brief_md}"
        )
        cfg_d = {
            **cfg,
            "smart_silence": False,
            "brain": {
                **(cfg.get("brain") or {}),
                "use_resume": False,
                "hermes_skills": "",
                "default_dm_skills": "",
                "default_group_skills": "",
                "system_prompt": "你是主人的私人微信秘书，只做基于事实的简明总结，绝不编造。",
            },
        }
        gen = brain.generate_reply(
            cfg_d,
            chat="digest",
            chat_name="每日简报",
            sender_name="",
            merged_text=prompt,
            kb_hits=[],
            history_msgs=[],
            session_id="",
            profile="readonly",
            skills="",
            persona_prompt="",
        )
        if not gen.get("error") and (gen.get("text") or "").strip():
            brief_md = gen["text"].strip()
            extractor = gen.get("backend") or "llm"

    return {
        "ok": True,
        "day": eff_day,
        "overview": ov,
        "extractor": extractor,
        "brief_markdown": brief_md,
        **facts,
    }


def answer_recall_query(
    store: Store,
    cfg: dict[str, Any],
    query: str,
    chat: str = "",
    limit: int = 20,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Fuzzy recall across historical WeChat messages ('谁说过开会/出差?')."""
    q = (query or "").strip()
    if not q:
        raise ValueError("缺 query 参数")
    hits = store.search_events(q, chat=chat, limit=limit)
    clean_hits = []
    for h in hits:
        ct = clean_wechat_text(h.get("text") or "")
        if ct and ct not in ("[表情包]", "[图片]"):
            clean_hits.append({**h, "text": ct})
    hits = clean_hits
    if not hits:
        return {
            "ok": True,
            "query": q,
            "hits": [],
            "answer": f"暂未在近期记录里搜到与「{q}」相关的聊天消息。",
            "extractor": "deterministic",
        }

    evidence_lines = []
    for h in hits[:12]:
        ts = int(h.get("ts") or 0)
        tstr = datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "--:--"
        who = "我" if h.get("mine") else (h.get("sender_name") or h.get("sender") or "对方")
        cname = h.get("chat_name") or h.get("chat") or ""
        evidence_lines.append(f"[{tstr}] ({cname}) {who}: {(h.get('text') or '')[:140]}")
    answer = "找到以下相关聊天记录：\n" + "\n".join(f"- {ln}" for ln in evidence_lines[:6])
    extractor = "deterministic"

    if use_llm and ((cfg.get("brain") or {}).get("backend") or "hermes") != "local":
        prompt = (
            f"主人问：「{q}」\n请严格根据下面命中的聊天记录，用 2~4 句话直接回答谁在什么时候、哪个会话里说过什么，引用准确，不要脑补。\n\n"
            + "\n".join(evidence_lines)
        )
        cfg_r = {
            **cfg,
            "smart_silence": False,
            "brain": {
                **(cfg.get("brain") or {}),
                "use_resume": False,
                "hermes_skills": "",
                "default_dm_skills": "",
                "default_group_skills": "",
                "system_prompt": "你是主人的微信记忆搜索助手，严格依据给定聊天证据回答。",
            },
        }
        gen = brain.generate_reply(
            cfg_r,
            chat=chat or "recall",
            chat_name="模糊回忆",
            sender_name="",
            merged_text=prompt,
            kb_hits=[],
            history_msgs=[],
            session_id="",
            profile="readonly",
            skills="",
            persona_prompt="",
        )
        if not gen.get("error") and (gen.get("text") or "").strip():
            answer = gen["text"].strip()
            extractor = gen.get("backend") or "llm"

    return {
        "ok": True,
        "query": q,
        "hits": hits,
        "answer": answer,
        "extractor": extractor,
    }
