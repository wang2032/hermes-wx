"""WeChat Chat-History Persona & Speaking-Style Distillation Pipeline."""
from __future__ import annotations

import collections
import datetime
import json
import os
import pathlib
import re
from typing import Any

from .. import brain, config as _cfg, kb
from ..store import Store
from ..wechat import WeChatClient

_PUNCT_ENDINGS = ("。", "！", "!", "？", "?", "~", "～", "…", "...")
_FILLER_TOKENS = (
    "哈哈",
    "哈哈哈",
    "笑死",
    "确实",
    "懂了",
    "收到",
    "好的",
    "行吧",
    "可以",
    "没事",
    "离谱",
    "绝了",
    "牛啊",
    "emmm",
    "ok",
    "OK",
    "嗯嗯",
    "好嘞",
    "卧槽",
    "救命",
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")
_STOP_NGRAMS = {
    "什么",
    "怎么",
    "这个",
    "那个",
    "不是",
    "就是",
    "可以",
    "没有",
    "一下",
    "现在",
    "今天",
    "明天",
    "我们",
    "你们",
    "他们",
    "如果",
    "因为",
    "所以",
    "感觉",
    "时候",
    "已经",
    "这样",
    "还是",
    "真的",
    "知道",
}


def _safe_slug(raw: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")
    return s[:48] or "custom"


def _skills_root() -> pathlib.Path:
    hermes_home = pathlib.Path(os.environ.get("HERMES_HOME") or (pathlib.Path.home() / ".hermes"))
    return hermes_home / "skills" / "social-media"


def _personas_dir() -> pathlib.Path:
    return _cfg.ROOT / "knowledge" / "personas"


def _parse_text_file(file_path: str, limit: int = 200) -> list[dict[str, Any]]:
    p = pathlib.Path(file_path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"未找到聊天记录文件: {file_path}")
    raw = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
            items = data.get("messages") if isinstance(data, dict) else data
            if isinstance(items, list):
                out: list[dict[str, Any]] = []
                for m in items[-limit:]:
                    if not isinstance(m, dict):
                        continue
                    txt = str(m.get("text") or m.get("content") or "").strip()
                    if not txt:
                        continue
                    out.append(
                        {
                            "ts": int(m.get("ts") or 0),
                            "mine": bool(m.get("mine", False)),
                            "sender_id": str(m.get("from") or m.get("sender") or ""),
                            "sender": "我" if m.get("mine") else str(m.get("from_name") or m.get("sender_name") or m.get("from") or "对方"),
                            "text": txt,
                        }
                    )
                return out
        except Exception:
            pass

    out_lines: list[dict[str, Any]] = []
    line_re = re.compile(r"^(?:\[([^\]]+)\]\s*)?([^:：\n]{1,32})[:：]\s*(.+)$")
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        m = line_re.match(ln)
        if m:
            sender = m.group(2).strip()
            txt = m.group(3).strip()
            out_lines.append(
                {
                    "ts": 0,
                    "mine": sender in ("我", "me", "Me", "ME", "自己"),
                    "sender_id": sender,
                    "sender": sender,
                    "text": txt,
                }
            )
        else:
            out_lines.append({"ts": 0, "mine": False, "sender_id": "", "sender": "成员", "text": ln})
    return out_lines[-limit:]


def _collect_chat_messages(
    store: Store,
    wx: WeChatClient | None,
    chat: str,
    limit: int = 120,
    file_path: str = "",
) -> list[dict[str, Any]]:
    if file_path:
        return _parse_text_file(file_path, limit=limit)

    msgs: list[dict[str, Any]] = []
    if wx is not None:
        try:
            res = wx.recent_messages(chat, limit=limit)
            if res.get("ok") and res.get("messages"):
                for m in res["messages"]:
                    txt = (m.get("text") or "").strip()
                    if not txt:
                        mt = int(m.get("msg_type") or 1)
                        if mt == 47:
                            txt = "[表情包]"
                        elif mt == 3:
                            txt = "[图片]"
                    if txt:
                        msgs.append(
                            {
                                "ts": int(m.get("ts") or 0),
                                "mine": bool(m.get("mine", False)),
                                "sender_id": str(m.get("from") or m.get("sender") or ""),
                                "sender": "我"
                                if m.get("mine")
                                else str(m.get("from_name") or m.get("from") or chat),
                                "text": txt,
                            }
                        )
        except Exception:
            pass

    if not msgs:
        evs = store.recent_events(limit=limit, chat=chat)
        for ev in reversed(evs):
            txt = (ev.get("text") or "").strip()
            if not txt or str(ev.get("action") or "").startswith("record-non-text"):
                continue
            msgs.append(
                {
                    "ts": int(ev.get("ts") or 0),
                    "mine": bool(ev.get("mine", False)),
                    "sender_id": str(ev.get("sender") or ""),
                    "sender": "我"
                    if ev.get("mine")
                    else str(ev.get("sender_name") or ev.get("sender") or chat),
                    "text": txt,
                }
            )
    return msgs


def _filter_target_messages(msgs: list[dict[str, Any]], target: str) -> list[dict[str, Any]]:
    t = (target or "all").strip()
    if not t or t.lower() == "all":
        return msgs
    if t.lower() == "me":
        mine = [m for m in msgs if m.get("mine")]
        return mine or msgs
    if t.lower() == "other":
        other = [m for m in msgs if not m.get("mine")]
        return other or msgs
    matched = [
        m
        for m in msgs
        if t in (m.get("sender_id") or "") or t in (m.get("sender") or "")
    ]
    return matched or msgs


def analyze_style_fingerprint(msgs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute objective speaking-style metrics from a list of messages."""
    text_msgs = [m for m in msgs if (m.get("text") or "").strip() and not m["text"].startswith("[")]
    if not text_msgs:
        text_msgs = [m for m in msgs if (m.get("text") or "").strip()]
    lengths = [len(m["text"]) for m in text_msgs]
    avg_len = round(sum(lengths) / len(lengths), 1) if lengths else 0.0
    short_ratio = round(sum(1 for n in lengths if n <= 18) / len(lengths), 2) if lengths else 0.0

    no_punct_end = 0
    tilde_cnt = 0
    exclaim_cnt = 0
    question_cnt = 0
    for m in text_msgs:
        s = m["text"].strip()
        if s and not s.endswith(_PUNCT_ENDINGS):
            no_punct_end += 1
        tilde_cnt += s.count("~") + s.count("～")
        exclaim_cnt += s.count("!") + s.count("！")
        question_cnt += s.count("?") + s.count("？")

    filler_counts = collections.Counter()
    phrase_counts = collections.Counter()
    for m in text_msgs:
        s = m["text"]
        for tk in _FILLER_TOKENS:
            if tk in s:
                filler_counts[tk] += s.count(tk)
        for seg in _CJK_RE.findall(s):
            if len(seg) in (2, 3) and seg not in _STOP_NGRAMS:
                phrase_counts[seg] += 1

    # Pick diverse sample messages (short, medium, expressive)
    seen_txt: set[str] = set()
    samples: list[str] = []
    for m in reversed(text_msgs):
        s = m["text"].strip()
        if len(s) < 2 or len(s) > 90 or s in seen_txt:
            continue
        seen_txt.add(s)
        samples.append(f"{m.get('sender') or '我'}: {s}")
        if len(samples) >= 10:
            break
    samples.reverse()

    return {
        "total_messages": len(msgs),
        "text_messages": len(text_msgs),
        "avg_chars": avg_len,
        "short_msg_ratio": short_ratio,
        "no_trailing_punct_ratio": round(no_punct_end / len(text_msgs), 2) if text_msgs else 0.0,
        "tilde_count": tilde_cnt,
        "exclaim_count": exclaim_cnt,
        "question_count": question_cnt,
        "top_fillers": [k for k, _ in filler_counts.most_common(6)],
        "top_phrases": [k for k, c in phrase_counts.most_common(8) if c >= 2],
        "samples": samples,
    }


def _format_transcript(msgs: list[dict[str, Any]], max_chars: int = 7000) -> str:
    lines: list[str] = []
    total = 0
    for m in msgs:
        ts = int(m.get("ts") or 0)
        tstr = datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "--:--"
        line = f"[{tstr}] {m.get('sender') or '?'}: {m.get('text') or ''}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def _extract_json_block(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.S)
    if m:
        s = m.group(1)
    else:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            s = s[start : end + 1]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _build_deterministic_result(
    label: str,
    target: str,
    fp: dict[str, Any],
    slug: str,
) -> dict[str, str]:
    avg = fp.get("avg_chars") or 15
    pace = "超短句为主（大多15字以内）" if (fp.get("short_msg_ratio") or 0) >= 0.65 else f"口语短句为主（平均约{avg}字）"
    punct = "句尾常不加句号，偏微信随手打字感" if (fp.get("no_trailing_punct_ratio") or 0) >= 0.5 else "标点相对完整"
    fillers = "、".join(fp.get("top_fillers") or []) or "（样本较少，暂无明显口头禅）"
    phrases = "、".join(fp.get("top_phrases") or []) or "（暂无高频词组）"
    sample_lines = "\n".join(f"- {s}" for s in (fp.get("samples") or [])) or "- （暂无文本样本）"

    persona_prompt = (
        f"针对「{label}」（蒸馏对象：{target}）："
        f"保持{pace}，{punct}；"
        f"常用语气词/口头禅参考：{fillers}。"
        f"只输出自然微信回复，禁用客服腔和长段分析。"
    )
    kb_md = (
        f"# 专属人设与群聊记忆：{label}\n\n"
        f"- 蒸馏对象：`{target}`\n"
        f"- 统计样本：{fp.get('text_messages', 0)} 条文本消息\n\n"
        f"## 说话风格画像\n"
        f"- 句长节奏：{pace}\n"
        f"- 标点习惯：{punct}\n"
        f"- 高频语气词/口头禅：{fillers}\n"
        f"- 高频词组/圈内用语：{phrases}\n\n"
        f"## 代表性真实原话样本\n{sample_lines}\n"
    )
    skill_md = (
        f"---\n"
        f"name: {slug}\n"
        f'description: "针对 {label} 蒸馏生成的微信专属聊天风格与分身 Skill。"\n'
        f"version: 1.0.0\n"
        f"platforms: [linux, macos, windows]\n"
        f"metadata:\n"
        f"  hermes:\n"
        f"    tags: [wechat, persona, distilled]\n"
        f'    umbrella: "social-media"\n'
        f"---\n\n"
        f"# 专属人设：{label}\n\n"
        f"## 说话风格约束\n"
        f"- 句长与节奏：{pace}\n"
        f"- 标点与断句：{punct}\n"
        f"- 常用口头禅/语气词：{fillers}\n"
        f"- 高频圈内词汇：{phrases}\n"
        f"- 严禁输出分析框架或 AI 套话，直接输出 1~2 句微信消息。\n\n"
        f"## 真实语气参考\n{sample_lines}\n"
    )
    return {"persona_prompt": persona_prompt, "kb_md": kb_md, "skill_md": skill_md}


def distill_chat_persona(
    store: Store,
    cfg: dict[str, Any],
    wx: WeChatClient | None,
    chat: str,
    chat_name: str = "",
    target: str = "all",
    limit: int = 120,
    file_path: str = "",
    slug: str = "",
    collection: str = "",
    write_skill: bool = True,
    bind_policy: bool = False,
    bind_mode: str = "draft",
    base_skills: str = "wechat-chat-core",
    use_llm: bool = True,
) -> dict[str, Any]:
    """Distill speaking style, catchphrases, and inside jokes from chat history."""
    chat_clean = (chat or "").strip()
    if not chat_clean:
        raise ValueError("缺 chat 参数")

    raw_msgs = _collect_chat_messages(store, wx, chat_clean, limit=limit, file_path=file_path)
    if not raw_msgs:
        return {"ok": False, "error": f"会话 {chat_clean} 暂无可用于蒸馏的聊天记录"}

    target_msgs = _filter_target_messages(raw_msgs, target)
    fp = analyze_style_fingerprint(target_msgs)
    label = f"{chat_name} ({chat_clean})" if chat_name and chat_name != chat_clean else chat_clean
    eff_slug = _safe_slug(slug or f"persona-{chat_clean.split('@')[0]}")
    if not eff_slug.startswith("persona-"):
        eff_slug = f"persona-{eff_slug}"
    eff_col = (collection or "").strip() or eff_slug.replace("-", "_")

    result = _build_deterministic_result(label, target, fp, eff_slug)
    used_backend = "deterministic"

    if use_llm and ((cfg.get("brain") or {}).get("backend") or "hermes") != "local":
        transcript = _format_transcript(raw_msgs[-80:])
        distill_prompt = (
            f"请根据以下微信聊天记录与客观语言统计，为会话「{label}」（目标风格：{target}）蒸馏出一套**真实可用、去AI味**的专属聊天人设。\n"
            f"务必严格输出一个合法 JSON 对象（不要额外解释），包含三个字符串字段：\n"
            f"1. `persona_prompt`：2~4句可直接注入系统提示词的精炼人设指令（含称呼、句长节奏、口头禅、分寸红线）。\n"
            f"2. `kb_markdown`：Markdown 格式的专属记忆与梗库（小节：## 关系定位与称呼 / ## 说话风格与口癖 / ## 群内黑话与常见梗 / ## 话题边界与避讳），仅写记录里能看出的真实特征，不要编造。\n"
            f"3. `skill_body`：Markdown 正文（不含 YAML frontmatter），总结在该会话/对象面前怎么接话、怎么开玩笑或守边界，并附 3~5 条还原该风格的简短回复示例。\n\n"
            f"客观统计特征：\n{json.dumps(fp, ensure_ascii=False)}\n\n"
            f"近期聊天样本：\n{transcript}"
        )
        cfg_distill = {
            **cfg,
            "smart_silence": False,
            "brain": {
                **(cfg.get("brain") or {}),
                "use_resume": False,
                "hermes_skills": "",
                "default_dm_skills": "",
                "default_group_skills": "",
                "system_prompt": (
                    "你是对话风格与人格特征蒸馏专家。只基于真实聊天记录提取说话节奏、口头禅、关系分寸和圈内梗，"
                    "不编造未出现过的事实，严格输出合法 JSON。"
                ),
            },
        }
        gen = brain.generate_reply(
            cfg_distill,
            chat=chat_clean,
            chat_name=chat_name,
            sender_name="",
            merged_text=distill_prompt,
            kb_hits=[],
            history_msgs=[],
            session_id="",
            profile="readonly",
            skills="",
            persona_prompt="",
        )
        if not gen.get("error") and (gen.get("text") or "").strip():
            parsed = _extract_json_block(gen["text"])
            if parsed:
                if (parsed.get("persona_prompt") or "").strip():
                    result["persona_prompt"] = str(parsed["persona_prompt"]).strip()
                if (parsed.get("kb_markdown") or "").strip():
                    result["kb_md"] = f"# 专属人设与群聊记忆：{label}\n\n" + str(parsed["kb_markdown"]).strip() + "\n"
                if (parsed.get("skill_body") or "").strip():
                    result["skill_md"] = (
                        f"---\n"
                        f"name: {eff_slug}\n"
                        f'description: "针对 {label} 蒸馏生成的微信专属聊天风格与分身 Skill。"\n'
                        f"version: 1.0.0\n"
                        f"platforms: [linux, macos, windows]\n"
                        f"metadata:\n"
                        f"  hermes:\n"
                        f"    tags: [wechat, persona, distilled]\n"
                        f'    umbrella: "social-media"\n'
                        f"---\n\n"
                        + str(parsed["skill_body"]).strip()
                        + "\n"
                    )
                used_backend = gen.get("backend") or "llm"

    personas_dir = _personas_dir()
    personas_dir.mkdir(parents=True, exist_ok=True)
    kb_file = personas_dir / f"{eff_slug}.md"
    kb_file.write_text(result["kb_md"], encoding="utf-8")

    ing = kb.ingest_path(store, str(kb_file), collection=eff_col, cfg=cfg, force=True)

    skill_file_str = ""
    if write_skill:
        sdir = _skills_root() / eff_slug
        sdir.mkdir(parents=True, exist_ok=True)
        sfile = sdir / "SKILL.md"
        sfile.write_text(result["skill_md"], encoding="utf-8")
        skill_file_str = str(sfile)

    policy_rec: dict[str, Any] | None = None
    if bind_policy:
        policy_chat = chat_clean
        if target and target.lower() not in ("all", "me", "other") and "@" in chat_clean and "/" not in chat_clean:
            policy_chat = f"{chat_clean}/{target}"
        base_list = [x.strip() for x in (base_skills or "").split(",") if x.strip()]
        if write_skill and eff_slug not in base_list:
            base_list.append(eff_slug)
        existing = store.get_policy(policy_chat)
        merged_cols = list((existing or {}).get("kb_collections") or [])
        if eff_col not in merged_cols:
            merged_cols.append(eff_col)
        policy_rec = store.set_policy(
            policy_chat,
            bind_mode if bind_mode in ("ignore", "draft", "auto") else "draft",
            chat_name=chat_name or "",
            note=f"蒸馏人设 ({target})",
            kb_collections=merged_cols,
            skills=",".join(base_list),
            persona_prompt=result["persona_prompt"],
        )

    return {
        "ok": True,
        "chat": chat_clean,
        "target": target,
        "slug": eff_slug,
        "collection": eff_col,
        "extractor": used_backend,
        "messages_analyzed": len(target_msgs),
        "fingerprint": fp,
        "persona_prompt": result["persona_prompt"],
        "kb_file": str(kb_file),
        "skill_file": skill_file_str,
        "kb_ingest": ing,
        "policy": policy_rec,
    }


def list_distilled_personas() -> dict[str, Any]:
    pdir = _personas_dir()
    sroot = _skills_root()
    kb_files = sorted(str(p) for p in pdir.glob("persona-*.md")) if pdir.is_dir() else []
    skill_files = sorted(str(p) for p in sroot.glob("persona-*/SKILL.md")) if sroot.is_dir() else []
    return {"ok": True, "kb_files": kb_files, "skill_files": skill_files}
