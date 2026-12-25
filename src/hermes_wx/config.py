"""Configuration loader for hermes-wx."""
from __future__ import annotations

import copy
import json
import os
import pathlib
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]

DEFAULTS: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 9000,
    "sendapi_url": "http://127.0.0.1:8779",
    "sendapi_token": "",
    "webhook_secret": "123456",
    "debounce_sec": 3.5,
    "group_debounce_sec": 6.0,
    "min_gap_sec": 30,
    "max_per_hour": 30,
    "default_dm_mode": "draft",
    "default_group_mode": "ignore",
    "ignore_official": True,
    "ignore_system": True,
    "smart_silence": True,
    "enable_image_vision": True,
    "control_chats": ["filehelper"],
    "enable_remote_control": True,
    "notify_control_chat": False,
    "send_mode": "full",
    "max_message_chars": 1800,
    "kb": {
        "backend": "local",
        "fallback_to_local": True,
        "default_dm_collections": [],
        "default_group_collections": [],
        "chunk_max_chars": 550,
        "chunk_overlap_chars": 80,
        "neighbor_window": 1,
        "embeddings": {
            "enabled": False,
            "base_url": "",
            "api_key": "",
            "model": "text-embedding-3-small",
            "timeout_sec": 15
        },
        "qmd": {
            "bin": "qmd",
            "mode": "query",
            "collections": [],
            "timeout_sec": 15,
        },
        "lightrag": {
            "base_url": "http://127.0.0.1:9621",
            "api_key": "",
            "mode": "hybrid",
            "timeout_sec": 20,
        },
        "http": {
            "search_url": "",
            "ingest_url": "",
            "headers": {},
            "timeout_sec": 15,
        },
    },
    "brain": {
        "backend": "hermes",
        "hermes_bin": "hermes",
        "hermes_timeout_sec": 60,
        "hermes_format": "stream-json",
        "hermes_source": "",
        "hermes_model": "",
        "hermes_fallback_models": [],
        "hermes_provider": "",
        "hermes_base_url": "",
        "hermes_api_key": "",
        "hermes_reasoning": "",
        "hermes_skills": "",
        "default_dm_skills": "",
        "default_group_skills": "",
        "hermes_max_turns": 0,
        "hermes_accept_hooks": True,
        "use_resume": True,
        "fallback_to_openai": True,
        "readonly_toolsets": "",
        "assistant_toolsets": "",
        "openai_base_url": "",
        "openai_api_key": "",
        "openai_model": "",
        "vision_base_url": "",
        "vision_api_key": "",
        "vision_model": "",
        "system_prompt": (
            "你现在代替本人在微信里回复消息。请结合知识库参考和最近对话，用真人在手机上打字的口吻自然回复："
            "短句口语、别端着、禁止客服腔和套话；不确定时直说问一下再回，绝不编造事实。"
        ),
    },
}


def data_dir() -> pathlib.Path:
    p = pathlib.Path(os.environ.get("HERMES_WX_DATA") or (ROOT / "data"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HERMES_WX_DB") or (data_dir() / "hermes_wx.db"))


def config_path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HERMES_WX_CONFIG") or (ROOT / "config.json"))


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULTS)
    cp = config_path()
    if cp.is_file():
        try:
            cfg = _deep_merge(cfg, json.loads(cp.read_text(encoding="utf-8")))
        except Exception:
            pass

    if os.environ.get("HERMES_WX_PORT"):
        cfg["port"] = int(os.environ["HERMES_WX_PORT"])
    if os.environ.get("HERMES_WX_HOST"):
        cfg["host"] = os.environ["HERMES_WX_HOST"]
    if os.environ.get("WXR_SENDAPI_URL"):
        cfg["sendapi_url"] = os.environ["WXR_SENDAPI_URL"]
    if os.environ.get("WXR_TOKEN"):
        cfg["sendapi_token"] = os.environ["WXR_TOKEN"]
    if os.environ.get("WXR_WEBHOOK_SECRET"):
        cfg["webhook_secret"] = os.environ["WXR_WEBHOOK_SECRET"]
    if os.environ.get("HERMES_WX_BACKEND"):
        cfg["brain"]["backend"] = os.environ["HERMES_WX_BACKEND"]
    if os.environ.get("HERMES_WX_KB_BACKEND"):
        cfg["kb"]["backend"] = os.environ["HERMES_WX_KB_BACKEND"]
    return cfg


def save_config(cfg: dict[str, Any]) -> pathlib.Path:
    cp = config_path()
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cp
