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
    "min_gap_sec": 30,
    "max_per_hour": 30,
    "default_dm_mode": "draft",
    "default_group_mode": "ignore",
    "ignore_official": True,
    "ignore_system": True,
    "brain": {
        "backend": "hermes",
        "hermes_bin": "hermes",
        "hermes_timeout_sec": 60,
        "openai_base_url": "",
        "openai_api_key": "",
        "openai_model": "",
        "system_prompt": (
            "你是主人的微信智能助手 Hermes-WX。请结合知识库检索结果与对话上下文，"
            "给出简洁、自然、靠谱的中文回复；不确定时直说需确认，不要编造事实。"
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
    return cfg


def save_config(cfg: dict[str, Any]) -> pathlib.Path:
    cp = config_path()
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cp
