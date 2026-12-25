"""Hermes Agent / OpenAI-compatible / Local KB fallback Brain."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
from typing import Any


def _build_prompt(
    system_prompt: str,
    chat: str,
    chat_name: str,
    sender_name: str,
    merged_text: str,
    kb_hits: list[dict[str, Any]],
    history_msgs: list[dict[str, Any]],
) -> str:
    kb_block = (
        "\n".join(
            f"[{i+1}] ({h.get('title') or h.get('source')}, score={h.get('score')}):\n{h.get('content')}"
            for i, h in enumerate(kb_hits)
        )
        if kb_hits
        else "（知识库暂无高相关命中）"
    )
    hist_block = (
        "\n".join(
            f"{'我' if m.get('mine') else (m.get('from') or sender_name or chat)}: {m.get('text') or ''}"
            for m in history_msgs[-10:]
            if m.get("text")
        )
        if history_msgs
        else "（无更早历史消息）"
    )
    who = f"{chat_name} ({chat})" if chat_name else chat
    snd = sender_name or who
    return (
        f"{system_prompt}\n\n"
        f"## 当前会话\n- 会话: {who}\n- 发送者: {snd}\n\n"
        f"## 知识库参考片段\n{kb_block}\n\n"
        f"## 最近对话上下文\n{hist_block}\n\n"
        f"## 对方最新发来的消息（已聚合）\n{merged_text}\n\n"
        f"请直接输出「准备发送给对方的微信回复正文」（不要加前缀标签或多余解释）。"
    )


def _run_hermes_cli(prompt: str, brain_cfg: dict[str, Any]) -> tuple[str, str]:
    bin_name = brain_cfg.get("hermes_bin") or "hermes"
    resolved = shutil.which(bin_name)
    if not resolved:
        raise FileNotFoundError(f"未找到 hermes 命令: {bin_name}")
    timeout = float(brain_cfg.get("hermes_timeout_sec") or 60)
    cmd = [resolved, "chat", "--oneshot", "--quiet", "--format", "text", "-q", prompt]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=os.environ.copy(),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"hermes exited {proc.returncode}: {err[:300]}")
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("hermes returned empty output")
    return out, "hermes"


def _run_openai_compat(prompt: str, brain_cfg: dict[str, Any]) -> tuple[str, str]:
    base = (brain_cfg.get("openai_base_url") or os.environ.get("OPENAI_BASE_URL") or "").rstrip("/")
    key = brain_cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY") or ""
    model = brain_cfg.get("openai_model") or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
    if not base or not key:
        raise RuntimeError("未配置 openai_base_url / openai_api_key")
    url = base + "/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        d = json.loads(resp.read().decode("utf-8"))
    txt = (d["choices"][0]["message"]["content"] or "").strip()
    return txt, f"openai:{model}"


def _run_local_fallback(merged_text: str, kb_hits: list[dict[str, Any]]) -> tuple[str, str]:
    if kb_hits:
        top = kb_hits[0]
        lines = [ln.strip() for ln in top["content"].splitlines() if ln.strip()]
        q_chars = set(merged_text)
        best = max(lines, key=lambda ln: sum(1 for ch in q_chars if ch in ln), default="")
        snippet = (best or top["content"].strip())[:200]
        return f"收到，关于「{merged_text[:24]}」参考资料如下：{snippet}", "local-kb"
    return f"收到你的消息：「{merged_text[:60]}」，我稍后核实后回复你。", "local-rule"


def generate_reply(
    cfg: dict[str, Any],
    chat: str,
    chat_name: str,
    sender_name: str,
    merged_text: str,
    kb_hits: list[dict[str, Any]],
    history_msgs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    bcfg = cfg.get("brain") or {}
    backend = (bcfg.get("backend") or "hermes").strip().lower()
    sys_prompt = bcfg.get("system_prompt") or ""
    prompt = _build_prompt(
        sys_prompt, chat, chat_name, sender_name, merged_text, kb_hits, history_msgs or []
    )

    err_note = ""
    try:
        if backend == "hermes":
            text, used = _run_hermes_cli(prompt, bcfg)
            return {"text": text, "backend": used, "error": ""}
        if backend == "openai":
            text, used = _run_openai_compat(prompt, bcfg)
            return {"text": text, "backend": used, "error": ""}
        text, used = _run_local_fallback(merged_text, kb_hits)
        return {"text": text, "backend": used, "error": ""}
    except Exception as e:
        err_note = f"{type(e).__name__}: {e}"
        text, used = _run_local_fallback(merged_text, kb_hits)
        return {"text": text, "backend": f"{used} (fallback)", "error": err_note}


def hermes_available(cfg: dict[str, Any]) -> bool:
    bin_name = (cfg.get("brain") or {}).get("hermes_bin") or "hermes"
    return bool(shutil.which(bin_name))
