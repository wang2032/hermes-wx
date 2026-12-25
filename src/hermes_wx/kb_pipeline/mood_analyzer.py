"""Real-time and daily dynamic mood, stress, and relationship-warmth analyzer."""
from __future__ import annotations

import collections
import datetime
import json
import re
import time
from typing import Any

from .. import brain
from ..store import Store
from ..wechat import WeChatClient

_POS_STRONG = ("开心", "太好了", "哈哈", "哈哈哈", "笑死", "绝了", "好耶", "期待", "圆满", "搞定", "舒服", "爽", "快乐", "幸福", "赞", "牛啊")
_POS_MILD = ("不错", "挺好", "可以", "棒", "好滴", "好嘞", "稳", "轻松", "顺利", "哈哈", "嘿嘿", "~", "～", "😂", "🤣", "😄", "🥳", "❤️", "👍")
_TIRED_CUES = ("好累", "累死", "困死", "好困", "熬夜", "加班", "通宵", "没睡", "顶不住", "emo", "低落", "难受", "唉", "疲惫", "撑不住", "头疼", "发烧", "生病", "好丧", "没劲")
_STRESS_CUES = ("急", "催", "来不及", "死线", "ddl", "DDL", "报错", "崩了", "出事", "紧张", "焦虑", "怎么办", "救命", "压力", "崩溃", "抓狂", "完蛋", "麻烦了", "卡住")
_FRICTION_CUES = ("无语", "算了", "随便", "呵呵", "懒得", "生气", "气死", "烦死", "烦", "失望", "不开心", "别提了", "服了", "敷衍", "滚", "烦不烦", "不想说")
_WARMTH_CUES = ("想你", "晚安", "早安", "注意休息", "辛苦", "抱抱", "谢谢", "感谢", "请你", "约饭", "见面", "陪你", "照顾好", "加油", "多喝水", "哈哈", "亲", "爱")
_COLD_SHORT = {"哦", "嗯", "行", "好", "哦。", "嗯。", "行。", "知道了", "随便"}
_SYSMSG_RE = re.compile(r"^\s*<(?:sysmsg|revokemsg)\b", re.I)
_TITLE_RE = re.compile(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", re.S | re.I)


def clean_wechat_text(raw: str) -> str:
    """Normalize WeChat XML payloads (quote-reply type=57, appmsg, emoji, sysmsg) into clean text."""
    s = (raw or "").strip()
    if not s:
        return ""
    if _SYSMSG_RE.match(s) or "<sysmsg" in s[:80]:
        return ""
    if s.startswith("<?xml") or s.startswith("<msg"):
        if "<emoji" in s and "<appmsg" not in s:
            return "[表情包]"
        if "<img " in s or "<img\n" in s:
            return "[图片]"
        m = _TITLE_RE.search(s)
        if m:
            title = re.sub(r"\s+", " ", m.group(1)).strip()
            return title
        return ""
    return s
_INVITE_CUES = ("约", "周末", "晚上", "一起", "吃饭", "喝杯", "打球", "见面", "有空吗", "去不去", "来不来")
_URGENT_CUES = ("尽快", "急", "今天内", "下班前", "催", "什么时候", "发我", "帮我看", "搞定了吗", "进度")
_COMFORT_CUES = ("好累", "烦死", "难受", "崩溃", "委屈", "不开心", "生病", "发烧", "睡不着", "emo")
_DECLINE_CUES = ("改天", "下次", "再说吧", "实在没空", "走不开", "忙不过来", "算了吧")
_SHARE_CUES = ("你看", "笑死", "绝了", "刚刚", "居然", "分享", "推荐", "买了个", "吃了")


def _local_day(ts: int) -> str:
    t = int(ts or time.time())
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d")


def _clamp(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def analyze_message_mood(text: str, ts: int = 0) -> dict[str, Any]:
    """Zero-latency deterministic mood/energy/stress/warmth scoring for a single WeChat message."""
    s = (text or "").strip()
    now_ts = int(ts or time.time())
    hour = datetime.datetime.fromtimestamp(now_ts).hour

    valence = 5
    energy = 50
    stress = 12
    warmth = 52
    signals: list[str] = []

    def _hit(words: tuple[str, ...]) -> list[str]:
        return [w for w in words if w in s]

    pos_s = _hit(_POS_STRONG)
    pos_m = _hit(_POS_MILD)
    tired = _hit(_TIRED_CUES)
    stres = _hit(_STRESS_CUES)
    frict = _hit(_FRICTION_CUES)
    warm = _hit(_WARMTH_CUES)

    if pos_s:
        valence += min(55, 24 + len(pos_s) * 14)
        energy += min(30, 12 + len(pos_s) * 8)
        warmth += min(25, 10 + len(pos_s) * 6)
        stress -= 8
        signals.extend(pos_s[:3])
    elif pos_m:
        valence += min(30, 12 + len(pos_m) * 8)
        energy += 8
        warmth += 10
        signals.extend(pos_m[:2])

    if tired:
        valence -= min(45, 20 + len(tired) * 12)
        energy -= min(38, 18 + len(tired) * 10)
        stress += min(30, 12 + len(tired) * 8)
        signals.extend(tired[:3])

    if stres:
        valence -= min(40, 16 + len(stres) * 10)
        energy += 12
        stress += min(65, 28 + len(stres) * 15)
        signals.extend(stres[:3])

    if frict:
        valence -= min(55, 25 + len(frict) * 14)
        warmth -= min(32, 14 + len(frict) * 8)
        stress += min(35, 15 + len(frict) * 8)
        signals.extend(frict[:3])

    if warm:
        warmth += min(38, 14 + len(warm) * 10)
        valence += 12
        signals.extend(w for w in warm[:2] if w not in signals)

    # Structural & punctuation signals
    if s in _COLD_SHORT:
        energy -= 18
        warmth -= 16
        valence -= 10
        signals.append("极简冷淡短句")
    elif len(s) <= 3 and not pos_s and not pos_m and not warm:
        energy -= 6

    ex_cnt = s.count("!") + s.count("！")
    q_cnt = s.count("?") + s.count("？")
    if ex_cnt >= 2:
        energy += 12
        if frict or stres:
            stress += 14
            signals.append("感叹号强烈")
    if q_cnt >= 2:
        stress += 12
        signals.append("连续追问")

    if 0 <= hour < 5:
        energy -= 10
        if tired or frict or stres:
            valence -= 8
            signals.append("深夜时段")

    valence = _clamp(valence, -100, 100)
    energy = _clamp(energy, 0, 100)
    stress = _clamp(stress, 0, 100)
    warmth = _clamp(warmth, 0, 100)

    # Pick dominant mood label + actionable summary
    if frict and valence <= -25:
        mood = "烦躁/冷淡"
        summary = "检测到抵触或冷淡信号，建议回复克制礼貌、先给台阶，别争对错也别强行玩梗。"
    elif stres and stress >= 48:
        mood = "焦虑/承压"
        summary = "对方当前紧迫感或压力较高，先给明确结论与进度响应，减少废话。"
    elif tired and (energy <= 40 or valence <= -15):
        mood = "疲惫/低落"
        summary = "有明显的疲惫或低气压信号，适合简短温和关心，别丢复杂长任务。"
    elif s in _COLD_SHORT and warmth < 40:
        mood = "敷衍/冷淡"
        summary = "回复偏极简，可能正忙或情绪一般，不宜连续追问。"
    elif valence >= 32:
        mood = "开心/松弛"
        summary = "对方语气轻松积极，适合顺着话题轻幽默接梗或积极互动。"
    elif warmth >= 68:
        mood = "亲近/热情"
        summary = "互动温度较高，可保持自然亲近语气回应。"
    else:
        mood = "平静/日常"
        summary = "情绪平稳日常，按正常关系分寸与节奏回应即可。"

    dedup_signals: list[str] = []
    for sig in signals:
        if sig and sig not in dedup_signals:
            dedup_signals.append(sig)

    # Infer primary communicative intent (inspired by WechatVibe / crush-monitor)
    if any(w in s for w in _DECLINE_CUES):
        intent = "婉拒/推迟"
    elif any(w in s for w in _COMFORT_CUES):
        intent = "求安慰/倾诉"
    elif any(w in s for w in _INVITE_CUES):
        intent = "邀约/约局"
    elif any(w in s for w in _URGENT_CUES):
        intent = "催促/同步"
    elif "?" in s or "？" in s or any(w in s for w in ("吗", "怎么", "哪里", "多少", "谁")):
        intent = "求助/提问"
    elif any(w in s for w in _SHARE_CUES):
        intent = "分享/吐槽"
    elif s in _COLD_SHORT:
        intent = "敷衍/收尾"
    else:
        intent = "日常寒暄"

    return {
        "mood": mood,
        "intent": intent,
        "valence": valence,
        "energy": energy,
        "stress": stress,
        "warmth": warmth,
        "signals": dedup_signals[:6],
        "summary": summary,
    }


def record_realtime_mood(store: Store, ev: dict[str, Any]) -> dict[str, Any] | None:
    """Analyze an incoming webhook message and persist a real-time mood snapshot."""
    chat = (ev.get("chat") or ev.get("from_user") or "").strip()
    raw_text = (ev.get("text") or "").strip()
    text = clean_wechat_text(raw_text)
    if not chat or not text or text in ("[表情包]", "[图片]"):
        return None
    if ev.get("mine"):
        return None
    if int(ev.get("msg_type") or 1) != 1:
        return None

    ts = int(ev.get("ts") or time.time())
    res = analyze_message_mood(text, ts=ts)
    return store.record_mood_snapshot(
        chat=chat,
        chat_name=(ev.get("chat_name") or "").strip(),
        sender=(ev.get("sender") or "").strip(),
        sender_name=(ev.get("sender_name") or "").strip(),
        mood=res["mood"],
        intent=res["intent"],
        valence=res["valence"],
        energy=res["energy"],
        stress=res["stress"],
        warmth=res["warmth"],
        signals=res["signals"],
        summary=res["summary"],
        sample_text=text[:160],
        source="realtime",
        ts=ts,
    )


def scan_recent_events_mood(store: Store, limit: int = 200) -> dict[str, Any]:
    """Backfill mood snapshots from historical incoming events stored in SQLite."""
    evs = store.recent_events(limit=limit)
    added = 0
    for ev in reversed(evs):
        if ev.get("mine"):
            continue
        chat = (ev.get("chat") or "").strip()
        text = clean_wechat_text(ev.get("text") or "")
        action = str(ev.get("action") or "")
        if not chat or not text or text in ("[表情包]", "[图片]") or chat.startswith("gh_") or chat in ("newsapp", "weixin", "brandsessionholder"):
            continue
        if action in ("webhook-test", "ignore-mine", "ignore-official", "ignore-system") or action.startswith("record-non-text"):
            continue
        ts = int(ev.get("ts") or 0)
        if store.has_mood_snapshot(chat=chat, ts=ts, sample_text=text[:160]):
            continue
        res = analyze_message_mood(text, ts=ts)
        store.record_mood_snapshot(
            chat=chat,
            chat_name=(ev.get("chat_name") or "").strip(),
            sender=(ev.get("sender") or "").strip(),
            sender_name=(ev.get("sender_name") or "").strip(),
            mood=res["mood"],
            intent=res["intent"],
            valence=res["valence"],
            energy=res["energy"],
            stress=res["stress"],
            warmth=res["warmth"],
            signals=res["signals"],
            summary=res["summary"],
            sample_text=text[:160],
            source="realtime",
            ts=ts or int(time.time()),
        )
        added += 1
    return {"ok": True, "scanned": len(evs), "added": added}


def _extract_json(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.S)
    if m:
        s = m.group(1)
    else:
        a, b = s.find("{"), s.rfind("}")
        if a != -1 and b > a:
            s = s[a : b + 1]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def analyze_chat_mood_deep(
    store: Store,
    cfg: dict[str, Any],
    wx: WeChatClient | None,
    chat: str,
    chat_name: str = "",
    limit: int = 60,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Run an on-demand / daily deep mood & relationship analysis for a specific chat."""
    chat_clean = (chat or "").strip()
    if not chat_clean:
        raise ValueError("缺 chat 参数")

    msgs: list[dict[str, Any]] = []
    if wx is not None:
        try:
            r = wx.recent_messages(chat_clean, limit=limit)
            if r.get("ok") and r.get("messages"):
                for m in r["messages"]:
                    txt = (m.get("text") or "").strip()
                    if txt:
                        msgs.append({
                            "ts": int(m.get("ts") or 0),
                            "mine": bool(m.get("mine", False)),
                            "sender": "我" if m.get("mine") else (m.get("from_name") or m.get("from") or chat_clean),
                            "text": txt,
                        })
        except Exception:
            pass

    if not msgs:
        evs = store.recent_events(limit=limit, chat=chat_clean)
        for ev in reversed(evs):
            txt = (ev.get("text") or "").strip()
            if not txt or str(ev.get("action") or "").startswith("record-non-text"):
                continue
            msgs.append({
                "ts": int(ev.get("ts") or 0),
                "mine": bool(ev.get("mine", False)),
                "sender": "我" if ev.get("mine") else (ev.get("sender_name") or ev.get("sender") or chat_clean),
                "text": txt,
            })

    other_msgs = [m for m in msgs if not m.get("mine")]
    sample_pool = other_msgs or msgs
    if not sample_pool:
        return {"ok": False, "error": f"会话 {chat_clean} 暂无可分析的近期消息"}

    scored = [analyze_message_mood(m["text"], ts=int(m.get("ts") or time.time())) for m in sample_pool]
    n = len(scored)
    avg_val = _clamp(round(sum(x["valence"] for x in scored) / n), -100, 100)
    avg_eng = _clamp(round(sum(x["energy"] for x in scored) / n), 0, 100)
    avg_str = _clamp(round(sum(x["stress"] for x in scored) / n), 0, 100)
    avg_warm = _clamp(round(sum(x["warmth"] for x in scored) / n), 0, 100)
    dominant = collections.Counter(x["mood"] for x in scored).most_common(1)[0][0]
    agg_signals: list[str] = []
    for x in scored:
        for sg in x["signals"]:
            if sg not in agg_signals:
                agg_signals.append(sg)

    summary = scored[-1]["summary"]
    intent = collections.Counter(x["intent"] for x in scored).most_common(1)[0][0]
    source = "daily_stat"

    if use_llm and ((cfg.get("brain") or {}).get("backend") or "hermes") != "local":
        lines = []
        for m in msgs[-50:]:
            ts = int(m.get("ts") or 0)
            tstr = datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "--:--"
            lines.append(f"[{tstr}] {m['sender']}: {m['text']}")
        transcript = "\n".join(lines)
        label = f"{chat_name} ({chat_clean})" if chat_name and chat_name != chat_clean else chat_clean
        prompt = (
            f"请结合以下近期微信聊天记录，对「{label}」当前/今日的**情绪心情、压力状态、关系温度与互动建议**做精准动态研判。\n"
            f"严格输出一个 JSON 对象，包含字段：\n"
            f"- `mood`: 简短心情标签（如 开心/松弛、平静/日常、疲惫/低落、焦虑/承压、烦躁/冷淡、亲近/热情）\n"
            f"- `valence`: -100 到 100 的整数（越负越低落/不满，越正越积极/开心）\n"
            f"- `energy`: 0 到 100 的整数（精力充沛程度）\n"
            f"- `stress`: 0 到 100 的整数（焦虑/工作或情绪压力程度）\n"
            f"- `warmth`: 0 到 100 的整数（对你的亲近/友好温度）\n"
            f"- `signals`: 字符串数组（最多5个具体情绪或意图线索）\n"
            f"- `summary`: 2句话以内的今日情绪解读 + 怎么回复最合适。\n\n"
            f"聊天记录：\n{transcript}"
        )
        cfg_m = {
            **cfg,
            "smart_silence": False,
            "brain": {
                **(cfg.get("brain") or {}),
                "use_resume": False,
                "hermes_skills": "",
                "default_dm_skills": "",
                "default_group_skills": "",
                "system_prompt": "你是微信对话情绪与关系动态观察助手，只输出客观、克制的 JSON 研判。",
            },
        }
        gen = brain.generate_reply(
            cfg_m,
            chat=chat_clean,
            chat_name=chat_name,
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
            obj = _extract_json(gen["text"])
            if obj:
                dominant = str(obj.get("mood") or dominant).strip() or dominant
                if obj.get("valence") is not None:
                    avg_val = _clamp(int(obj["valence"]), -100, 100)
                if obj.get("energy") is not None:
                    avg_eng = _clamp(int(obj["energy"]), 0, 100)
                if obj.get("stress") is not None:
                    avg_str = _clamp(int(obj["stress"]), 0, 100)
                if obj.get("warmth") is not None:
                    avg_warm = _clamp(int(obj["warmth"]), 0, 100)
                if isinstance(obj.get("signals"), list):
                    agg_signals = [str(s).strip() for s in obj["signals"] if str(s).strip()][:6]
                if (obj.get("summary") or "").strip():
                    summary = str(obj["summary"]).strip()
                source = f"llm:{gen.get('backend') or 'llm'}"

    now_ts = int(time.time())
    rec = store.record_mood_snapshot(
        chat=chat_clean,
        chat_name=chat_name,
        sender="",
        sender_name="",
        mood=dominant,
        intent=intent,
        valence=avg_val,
        energy=avg_eng,
        stress=avg_str,
        warmth=avg_warm,
        signals=agg_signals[:6],
        summary=summary,
        sample_text=sample_pool[-1]["text"][:160],
        source=source,
        ts=now_ts,
    )
    return {"ok": True, "messages_analyzed": len(sample_pool), "snapshot": rec}


def compute_chat_dynamics(store: Store, chat: str, days: int = 14) -> dict[str, Any]:
    """Compute interaction rhythm, initiation ratio, reply latency, and 6-dim style radar."""
    evs = store.chat_events_window(chat=chat, days=days, limit=400)
    if not evs:
        return {
            "chat": chat,
            "total_msgs": 0,
            "mine_msgs": 0,
            "other_msgs": 0,
            "my_init_ratio": 0.5,
            "avg_other_reply_min": 0.0,
            "avg_my_reply_min": 0.0,
            "relationship_stage": "暂无互动",
            "radar": {"活力": 50, "幽默": 50, "平和": 50, "主动": 50, "关怀": 50, "亲近": 50},
            "bubbles": [],
        }

    mine_cnt = sum(1 for e in evs if e.get("mine"))
    other_cnt = len(evs) - mine_cnt
    my_inits = 0
    other_inits = 0
    my_latencies: list[int] = []
    other_latencies: list[int] = []
    prev_ev: dict[str, Any] | None = None

    other_scores: list[dict[str, Any]] = []
    bubbles: list[dict[str, Any]] = []

    for e in evs:
        ts = int(e.get("ts") or 0)
        is_mine = bool(e.get("mine"))
        txt = clean_wechat_text(e.get("text") or "")
        if not txt:
            continue
        if prev_ev is None or (ts - int(prev_ev.get("ts") or 0)) >= 7200:
            if is_mine:
                my_inits += 1
            else:
                other_inits += 1
        elif bool(prev_ev.get("mine")) != is_mine:
            gap = ts - int(prev_ev.get("ts") or 0)
            if 0 <= gap < 7200:
                if is_mine:
                    my_latencies.append(gap)
                else:
                    other_latencies.append(gap)
        prev_ev = e

        sc = None
        if not is_mine:
            sc = analyze_message_mood(txt, ts=ts)
            other_scores.append(sc)
        bubbles.append({
            "ts": ts,
            "mine": is_mine,
            "sender": "我" if is_mine else (e.get("sender_name") or e.get("sender") or chat),
            "text": txt,
            "mood": sc["mood"] if sc else "",
            "intent": sc["intent"] if sc else "",
            "valence": sc["valence"] if sc else 0,
            "signals": sc["signals"] if sc else [],
        })

    tot_inits = my_inits + other_inits
    my_init_ratio = round(my_inits / tot_inits, 2) if tot_inits else 0.5
    avg_my_min = round(sum(my_latencies) / len(my_latencies) / 60.0, 1) if my_latencies else 0.0
    avg_other_min = round(sum(other_latencies) / len(other_latencies) / 60.0, 1) if other_latencies else 0.0

    # 6-dimension style radar for the contact/group
    if other_scores:
        n = len(other_scores)
        avg_eng = round(sum(x["energy"] for x in other_scores) / n)
        avg_warm = round(sum(x["warmth"] for x in other_scores) / n)
        avg_str = round(sum(x["stress"] for x in other_scores) / n)
        humor_hits = sum(1 for b in bubbles if not b["mine"] and any(w in b["text"] for w in ("哈哈", "笑死", "😂", "🤣", "离谱", "绝了")))
        humor = _clamp(35 + round((humor_hits / n) * 90), 10, 98)
        calm = _clamp(100 - avg_str, 10, 98)
        proactive = _clamp(round((1 - my_init_ratio) * 100), 10, 98)
        care_hits = sum(1 for b in bubbles if not b["mine"] and any(w in b["text"] for w in _WARMTH_CUES))
        care = _clamp(35 + round((care_hits / n) * 110), 10, 98)
    else:
        avg_eng, humor, calm, proactive, care, avg_warm = 50, 50, 50, 50, 50, 50

    avg_val = round(sum(x["valence"] for x in other_scores) / len(other_scores)) if other_scores else 0
    if len(evs) >= 20 and avg_warm >= 65 and avg_val >= 10:
        stage = "热络亲近"
    elif avg_val <= -20 or avg_str >= 55:
        stage = "承压/需安抚"
    elif len(evs) >= 6:
        stage = "稳定互动"
    else:
        stage = "轻量往来"

    return {
        "chat": chat,
        "total_msgs": len(evs),
        "mine_msgs": mine_cnt,
        "other_msgs": other_cnt,
        "my_init_ratio": my_init_ratio,
        "avg_other_reply_min": avg_other_min,
        "avg_my_reply_min": avg_my_min,
        "relationship_stage": stage,
        "radar": {
            "活力": avg_eng,
            "幽默": humor,
            "平和": calm,
            "主动": proactive,
            "关怀": care,
            "亲近": avg_warm,
        },
        "bubbles": bubbles[-40:],
    }


def build_mood_context_hint(store: Store, chat: str, sender: str = "") -> str:
    """Return a concise 1-line mood cue for prompt conditioning using time-decayed metrics."""
    snap = store.latest_mood_for_chat(chat, sender=sender)
    if not snap:
        return ""
    age = int(time.time()) - int(snap.get("ts") or 0)
    if age > 12 * 3600:
        return ""
    val = int(snap.get("effective_valence") if snap.get("effective_valence") is not None else (snap.get("valence") or 0))
    stress = int(snap.get("effective_stress") if snap.get("effective_stress") is not None else (snap.get("stress") or 0))
    mood = snap.get("mood") or ""
    intent = snap.get("intent") or ""
    tag = f"{mood}·{intent}" if intent else mood
    if stress >= 48 or val <= -20:
        sigs = "、".join(snap.get("signals") or [])
        extra = f"（线索：{sigs}）" if sigs else ""
        return f"对方近期情绪状态偏「{tag}」{extra}；回复注意共情与分寸，不要硬抖机灵。"
    if val >= 40:
        return f"对方近期情绪偏「{tag}」，氛围轻松，可自然互动。"
    return ""
