"""Hermes Agent (stream-json + --resume) / OpenAI-compatible / Local KB fallback Brain."""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from typing import Any


_AI_OPENER_RE = re.compile(
    r"^(?:收到您的[^，。\n]*[，。\n]\s*|很高兴为您[^，。\n]*[，。\n]\s*|作为一个[^，。\n]*[，。\n]\s*|总而言之[，,：:]\s*|值得一提的是[，,：:]\s*|说到底[，,：:]\s*|总的来说[，,：:]\s*|根据您的[^，。\n]*[，。\n]\s*)"
)


def humanize_wechat_reply(text: str, profile: str = "readonly") -> str:
    """Strip common LLM/AI-slop formatting from external WeChat replies while preserving exact facts."""
    s = (text or "").strip()
    if not s or is_no_reply(s) or profile == "assistant":
        return s

    # Remove markdown bold/italic wrappers that never appear in real WeChat typing
    s = re.sub(r"\*\*([^\n*]{1,60})\*\*", r"\1", s)
    s = re.sub(r"`([^\n`]{1,40})`", r"\1", s)
    # Collapse 3+ blank lines
    s = re.sub(r"\n{3,}", "\n\n", s).strip()

    # Strip robotic AI openers only when substantial body remains
    m = _AI_OPENER_RE.match(s)
    if m and len(s) - m.end() >= 4:
        s = s[m.end() :].strip()

    # Single short sentence with trailing '。' feels robotic on WeChat -> trim final '。'
    if "\n" not in s and len(s) <= 36 and s.endswith("。") and s.count("。") == 1:
        s = s[:-1].strip()
    return s


def _format_hist_line(m: dict[str, Any], sender_name: str, chat: str) -> str:
    ts = int(m.get("ts") or 0)
    tstr = f"[{datetime.datetime.fromtimestamp(ts).strftime('%H:%M')}] " if ts else ""
    who = "我" if m.get("mine") else (m.get("from_name") or m.get("from") or sender_name or chat)
    txt = (m.get("text") or "").strip()
    if not txt:
        mt = int(m.get("msg_type") or 1)
        if mt == 3:
            txt = "[图片]"
        elif mt == 34:
            txt = "[语音]"
        elif mt == 43:
            txt = "[视频]"
        elif mt == 47:
            txt = "[表情包]"
    return f"{tstr}{who}: {txt}" if txt else ""


def is_no_reply(text: str) -> bool:
    t = (text or "").strip().strip("`'\"").strip()
    return t.upper() in ("[NO_REPLY]", "NO_REPLY", "[SILENT]", "SILENT") or t in ("无需回复", "暂不回复")


def _build_prompt(
    system_prompt: str,
    chat: str,
    chat_name: str,
    sender_name: str,
    merged_text: str,
    kb_hits: list[dict[str, Any]],
    history_msgs: list[dict[str, Any]],
    profile: str = "readonly",
    smart_silence: bool = True,
    persona_prompt: str = "",
    mood_hint: str = "",
) -> str:
    kb_block = (
        "\n".join(
            f"[{i+1}] ({h.get('heading_path') or h.get('title') or h.get('source')}, col={h.get('collection') or 'default'}, score={h.get('score')}):\n{h.get('content')}"
            for i, h in enumerate(kb_hits)
        )
        if kb_hits
        else "（知识库暂无高相关命中）"
    )
    hist_lines = [_format_hist_line(m, sender_name, chat) for m in history_msgs[-15:]]
    hist_lines = [ln for ln in hist_lines if ln]
    hist_block = "\n".join(hist_lines) if hist_lines else "（无更早历史消息）"

    who = f"{chat_name} ({chat})" if chat_name else chat
    snd = sender_name or who
    is_group = chat.endswith("@chatroom")
    mode_hint = (
        "当前为【主人指令模式 (assistant)】：可直接协助查询整理信息、联网或调用工具完成任务。"
        if profile == "assistant"
        else (
            "当前为【对外代聊模式 (readonly)】：严禁直接调用工具外发消息；只输出你准备替本人在微信里发送的口语正文。\n"
            "【去AI味硬约束】：\n"
            "- 禁止任何客服腔、模板开头（收到/很高兴为您/总而言之/当然可以）、Markdown加粗(**)或长篇分点说教。\n"
            "- 像真人在手机上打字：1~2 句短句为主（每句尽量不超过25字），口语自然，多句之间可用换行分开方便拆条发送；日常短句末尾不要硬加句号「。」。\n"
            "- 若对方在问实操问题或发了链接，可用只读工具查清后，用朋友间大白话把关键结论说清楚（3~4行内）。"
        )
    )
    silence_rule = (
        "\n## 回复判断准则（极其重要，避免机械刷屏）\n"
        "- 你是在参与真实的微信聊天，**不需要每句话都一问一答**。\n"
        "- 请结合「最近对话上下文」和「最新消息」综合判断：\n"
        "  1. 如果对方只是发了纯语气词/感叹/简短附和（如「哈哈」「嗯嗯」「好的」「哦」「1」）、表情包、或明显还没说完、或群友之间在互相聊且不需要你接话、或你上一句刚说过无需重复回应——**请直接输出 `[NO_REPLY]`**（不要加任何标点或解释）。\n"
        "  2. 只有当对方在提问、求助、发图求看、@或明确和你搭话、或按上下文自然需要接一句时，才输出回复正文。\n"
        "  3. 回复要口语化、简短自然、像真人在微信打字，禁用「收到你的消息…」「我将为您核实…」等客服腔。\n"
        "  4. 若消息中已包含 `[对方发送了一张图片...]`，说明中枢已完成图片解密尝试；严禁自己调用终端/文件搜索工具去翻本机缓存或探测 `:8779`。"
        if smart_silence
        else ""
    )
    scene = "微信群聊" if is_group else "微信私聊"
    persona_block = (
        f"\n\n## 当前会话专属人设与风格要求\n{persona_prompt.strip()}"
        if persona_prompt and persona_prompt.strip()
        else ""
    )
    mood_block = (
        f"\n\n## 实时情绪参考\n{mood_hint.strip()}"
        if mood_hint and mood_hint.strip()
        else ""
    )
    return (
        f"{system_prompt}{persona_block}{mood_block}\n{mode_hint}\n{silence_rule}\n\n"
        f"## 当前会话\n- 场景: {scene}\n- 会话: {who}\n- 最新发言者: {snd}\n\n"
        f"## 知识库参考片段\n{kb_block}\n\n"
        f"## 最近对话上下文\n{hist_block}\n\n"
        f"## 最新消息（已防抖聚合，含图片识别结果）\n{merged_text}\n\n"
        f"请直接输出「准备发送给对方的微信回复正文」（若判断无需回复，请只输出 `[NO_REPLY]`）。"
    )


def parse_stream_json(raw_stdout: str) -> dict[str, Any]:
    """Parse JSONL emitted by `hermes chat --format stream-json`."""
    session_id = ""
    text_chunks: list[str] = []
    final_text = ""
    tool_calls: list[dict[str, Any]] = []
    active_tools: dict[str, dict[str, Any]] = {}
    tokens: dict[str, Any] = {}
    duration_ms = 0
    error = ""
    exit_code = 0

    for line in (raw_stdout or "").splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        etype = ev.get("type")
        if etype == "system" and ev.get("subtype") == "init":
            if ev.get("session_id"):
                session_id = str(ev["session_id"])
        elif etype == "text":
            if ev.get("text"):
                text_chunks.append(str(ev["text"]))
        elif etype == "tool_use":
            key = str(ev.get("tool_call_id") or ev.get("name") or len(tool_calls))
            rec = {
                "name": str(ev.get("name") or "unknown"),
                "tool_call_id": ev.get("tool_call_id") or "",
                "input": ev.get("input") if isinstance(ev.get("input"), dict) else {},
                "output": "",
                "duration_ms": 0,
                "is_error": False,
            }
            active_tools[key] = rec
            tool_calls.append(rec)
        elif etype == "tool_result":
            key = str(ev.get("tool_call_id") or ev.get("name") or "")
            rec = active_tools.pop(key, None)
            if rec is None:
                rec = {
                    "name": str(ev.get("name") or "unknown"),
                    "tool_call_id": ev.get("tool_call_id") or "",
                    "input": {},
                }
                tool_calls.append(rec)
            rec["output"] = str(ev.get("output") or "")[:1000]
            rec["duration_ms"] = int(ev.get("duration_ms") or 0)
            rec["is_error"] = bool(ev.get("is_error", False))
        elif etype == "result":
            if ev.get("session_id"):
                session_id = str(ev["session_id"])
            if ev.get("text"):
                final_text = str(ev["text"])
            if isinstance(ev.get("tokens"), dict):
                tokens = ev["tokens"]
            duration_ms = int(ev.get("duration_ms") or 0)
            exit_code = int(ev.get("exit_code") or 0)
            if ev.get("error"):
                error = str(ev["error"])

    resolved_text = (final_text or "".join(text_chunks)).strip()
    return {
        "session_id": session_id,
        "text": resolved_text,
        "tool_calls": tool_calls,
        "tokens": tokens,
        "duration_ms": duration_ms,
        "exit_code": exit_code,
        "error": error,
    }


def _invoke_hermes_once(
    resolved_bin: str,
    prompt: str,
    brain_cfg: dict[str, Any],
    session_id: str = "",
    profile: str = "readonly",
    skills_override: str | None = None,
) -> dict[str, Any]:
    timeout = float(brain_cfg.get("hermes_timeout_sec") or 60)
    fmt = (brain_cfg.get("hermes_format") or "stream-json").strip().lower()
    if fmt not in ("stream-json", "text"):
        fmt = "stream-json"

    cmd = [resolved_bin, "chat", "--oneshot", "--format", fmt, "--query-file", "-"]
    if fmt == "text":
        cmd.append("--quiet")
    if session_id and brain_cfg.get("use_resume", True):
        cmd.extend(["--resume", session_id])

    src = (brain_cfg.get("hermes_source") or "").strip()
    if src:
        cmd.extend(["--source", src])

    model = (brain_cfg.get("hermes_model") or "").strip()
    if model:
        cmd.extend(["--model", model])

    base_url = (brain_cfg.get("hermes_base_url") or "").strip()
    api_key = (brain_cfg.get("hermes_api_key") or "").strip()
    provider = (brain_cfg.get("hermes_provider") or ("custom" if base_url else "")).strip()
    if provider:
        cmd.extend(["--provider", provider])
    if base_url:
        cmd.extend(["--base-url", base_url])
    if api_key:
        cmd.extend(["--api-key", api_key])

    reasoning = (brain_cfg.get("hermes_reasoning") or "").strip()
    if reasoning:
        cmd.extend(["--reasoning", reasoning])

    skills = (
        skills_override if skills_override is not None else (brain_cfg.get("hermes_skills") or "")
    ).strip()
    if skills:
        cmd.extend(["--skills", skills])

    max_turns = int(brain_cfg.get("hermes_max_turns") or 0)
    if max_turns > 0:
        cmd.extend(["--max-turns", str(max_turns)])

    if brain_cfg.get("hermes_accept_hooks", True):
        cmd.append("--accept-hooks")

    toolsets_key = "assistant_toolsets" if profile == "assistant" else "readonly_toolsets"
    toolsets = (brain_cfg.get(toolsets_key) or "").strip()
    if toolsets:
        cmd.extend(["--toolsets", toolsets])

    t0 = time.time()
    proc = subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=os.environ.copy(),
    )
    elapsed_ms = int((time.time() - t0) * 1000)

    if fmt == "stream-json":
        parsed = parse_stream_json(proc.stdout or "")
        if proc.returncode != 0 or parsed["exit_code"] != 0 or parsed["error"]:
            err = parsed["error"] or (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"hermes exited {proc.returncode or parsed['exit_code']}: {err[:300]}")
        if not parsed["text"]:
            raise RuntimeError("hermes stream-json returned empty output")
        if not parsed["duration_ms"]:
            parsed["duration_ms"] = elapsed_ms
        return {
            "text": parsed["text"],
            "backend": "hermes:stream-json",
            "session_id": parsed["session_id"] or session_id,
            "tool_calls": parsed["tool_calls"],
            "tokens": parsed["tokens"],
            "duration_ms": parsed["duration_ms"],
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"hermes exited {proc.returncode}: {err[:300]}")
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("hermes returned empty output")
    return {
        "text": out,
        "backend": "hermes:text",
        "session_id": session_id,
        "tool_calls": [],
        "tokens": {},
        "duration_ms": elapsed_ms,
    }


def _run_hermes_cli(
    prompt: str,
    brain_cfg: dict[str, Any],
    session_id: str = "",
    profile: str = "readonly",
    skills_override: str | None = None,
) -> dict[str, Any]:
    bin_name = brain_cfg.get("hermes_bin") or "hermes"
    resolved = shutil.which(bin_name)
    if not resolved:
        raise FileNotFoundError(f"未找到 hermes 命令: {bin_name}")

    primary_model = (brain_cfg.get("hermes_model") or "").strip()
    fallbacks = [str(m).strip() for m in (brain_cfg.get("hermes_fallback_models") or []) if str(m).strip()]
    models_to_try = [primary_model] + [m for m in fallbacks if m != primary_model]

    errors: list[str] = []
    for idx, model_name in enumerate(models_to_try):
        cfg_try = brain_cfg if idx == 0 else {**brain_cfg, "hermes_model": model_name}
        sid_try = session_id if idx == 0 else ""
        try:
            return _invoke_hermes_once(
                resolved,
                prompt,
                cfg_try,
                session_id=sid_try,
                profile=profile,
                skills_override=skills_override,
            )
        except Exception as e:
            err_msg = str(e)
            if sid_try and cfg_try.get("use_resume", True):
                try:
                    return _invoke_hermes_once(
                        resolved,
                        prompt,
                        cfg_try,
                        session_id="",
                        profile=profile,
                        skills_override=skills_override,
                    )
                except Exception as e2:
                    err_msg = f"{e} | fresh: {e2}"
            errors.append(f"{model_name or 'default'}: {err_msg}")
    raise RuntimeError(" ; ".join(errors) if errors else "hermes failed")


def _run_openai_compat(prompt: str, brain_cfg: dict[str, Any], profile: str = "readonly") -> dict[str, Any]:
    base = (brain_cfg.get("openai_base_url") or os.environ.get("OPENAI_BASE_URL") or "").rstrip("/")
    key = brain_cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY") or ""
    model = brain_cfg.get("openai_model") or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
    if not base or not key:
        raise RuntimeError("未配置 openai_base_url / openai_api_key")
    url = base + "/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.35 if profile == "assistant" else 0.72,
    }
    t0 = time.time()
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        d = json.loads(resp.read().decode("utf-8"))
    txt = (d["choices"][0]["message"]["content"] or "").strip()
    usage = d.get("usage") or {}
    tokens = {
        "input": usage.get("prompt_tokens") or 0,
        "output": usage.get("completion_tokens") or 0,
        "total": usage.get("total_tokens") or 0,
    }
    return {
        "text": txt,
        "backend": f"openai:{model}",
        "session_id": "",
        "tool_calls": [],
        "tokens": tokens,
        "duration_ms": int((time.time() - t0) * 1000),
    }


def _run_local_fallback(merged_text: str, kb_hits: list[dict[str, Any]]) -> dict[str, Any]:
    if kb_hits:
        top = kb_hits[0]
        lines = [ln.strip() for ln in top["content"].splitlines() if ln.strip()]
        q_chars = set(merged_text)
        best = max(lines, key=lambda ln: sum(1 for ch in q_chars if ch in ln), default="")
        snippet = (best or top["content"].strip())[:200]
        return {
            "text": f"收到，关于「{merged_text[:24]}」参考资料如下：{snippet}",
            "backend": "local-kb",
            "session_id": "",
            "tool_calls": [],
            "tokens": {},
            "duration_ms": 0,
        }
    return {
        "text": f"收到你的消息：「{merged_text[:60]}」，我稍后核实后回复你。",
        "backend": "local-rule",
        "session_id": "",
        "tool_calls": [],
        "tokens": {},
        "duration_ms": 0,
    }


def describe_image(
    cfg: dict[str, Any],
    b64_data: str,
    mime: str = "image/jpeg",
    context_hint: str = "",
) -> dict[str, Any]:
    """Use an OpenAI-compatible Vision model to describe a decoded WeChat image."""
    bcfg = cfg.get("brain") or {}
    base = (
        bcfg.get("vision_base_url")
        or bcfg.get("openai_base_url")
        or bcfg.get("hermes_base_url")
        or os.environ.get("OPENAI_BASE_URL")
        or ""
    ).rstrip("/")
    key = (
        bcfg.get("vision_api_key")
        or bcfg.get("openai_api_key")
        or bcfg.get("hermes_api_key")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    model = (
        bcfg.get("vision_model")
        or bcfg.get("openai_model")
        or bcfg.get("hermes_model")
        or os.environ.get("OPENAI_MODEL")
        or ""
    ).strip()
    if not base or not key or not model or not b64_data:
        return {"ok": False, "text": "", "error": "未配置视觉模型或图片数据为空"}

    prompt = (
        "请用简洁、准确的中文描述这张微信聊天图片的内容。"
        "如果有文字、截图报错、账单金额、时间地点或二维码/链接信息，请完整提取关键信息；"
        "如果是普通生活照或表情，概括主要画面和情绪即可，不超过120字。"
    )
    if context_hint:
        prompt += f"\n附带上下文提示：{context_hint[:120]}"

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_data}"}},
                ],
            }
        ],
        "temperature": 0.2,
        "max_tokens": 500,
    }
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25.0) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        msg = d["choices"][0]["message"]
        txt = (msg.get("content") or msg.get("reasoning_content") or "").strip()
        return {"ok": bool(txt), "text": txt, "model": model, "error": ""}
    except Exception as e:
        return {"ok": False, "text": "", "model": model, "error": f"{type(e).__name__}: {e}"}


def generate_reply(
    cfg: dict[str, Any],
    chat: str,
    chat_name: str,
    sender_name: str,
    merged_text: str,
    kb_hits: list[dict[str, Any]],
    history_msgs: list[dict[str, Any]] | None = None,
    session_id: str = "",
    profile: str = "readonly",
    skills: str | None = None,
    persona_prompt: str = "",
    mood_hint: str = "",
) -> dict[str, Any]:
    bcfg = cfg.get("brain") or {}
    backend = (bcfg.get("backend") or "hermes").strip().lower()
    sys_prompt = bcfg.get("system_prompt") or ""
    smart_silence = bool(cfg.get("smart_silence", True))
    prompt = _build_prompt(
        sys_prompt,
        chat,
        chat_name,
        sender_name,
        merged_text,
        kb_hits,
        history_msgs or [],
        profile=profile,
        smart_silence=smart_silence,
        persona_prompt=persona_prompt,
        mood_hint=mood_hint,
    )

    try:
        if backend == "hermes":
            try:
                res = _run_hermes_cli(
                    prompt,
                    bcfg,
                    session_id=session_id,
                    profile=profile,
                    skills_override=skills,
                )
                res["text"] = humanize_wechat_reply(res.get("text") or "", profile=profile)
                return {**res, "error": ""}
            except Exception as hermes_err:
                if bcfg.get("fallback_to_openai", True):
                    oa_cfg = {
                        **bcfg,
                        "openai_base_url": bcfg.get("openai_base_url") or bcfg.get("hermes_base_url") or "",
                        "openai_api_key": bcfg.get("openai_api_key") or bcfg.get("hermes_api_key") or "",
                        "openai_model": bcfg.get("openai_model") or bcfg.get("hermes_model") or "",
                    }
                    if oa_cfg["openai_base_url"] and oa_cfg["openai_api_key"] and oa_cfg["openai_model"]:
                        try:
                            res = _run_openai_compat(prompt, oa_cfg, profile=profile)
                            res["backend"] = f"{res['backend']} (hermes->openai)"
                            res["text"] = humanize_wechat_reply(res.get("text") or "", profile=profile)
                            return {**res, "error": ""}
                        except Exception as oa_err:
                            raise RuntimeError(f"hermes: {hermes_err} ; openai: {oa_err}") from oa_err
                raise
        if backend == "openai":
            res = _run_openai_compat(prompt, bcfg, profile=profile)
            res["text"] = humanize_wechat_reply(res.get("text") or "", profile=profile)
            return {**res, "error": ""}
        res = _run_local_fallback(merged_text, kb_hits)
        return {**res, "error": ""}
    except Exception as e:
        err_note = f"{type(e).__name__}: {e}"
        res = _run_local_fallback(merged_text, kb_hits)
        res["backend"] = f"{res['backend']} (fallback)"
        res["error"] = err_note
        return res


def hermes_available(cfg: dict[str, Any]) -> bool:
    bin_name = (cfg.get("brain") or {}).get("hermes_bin") or "hermes"
    return bool(shutil.which(bin_name))
