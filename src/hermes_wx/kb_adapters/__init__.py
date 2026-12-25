"""Factory for Knowledge Base adapters."""
from __future__ import annotations

from typing import Any

from ..store import Store
from .base import KBAdapter
from .http_adapter import HttpKBAdapter
from .lightrag_adapter import LightRagKBAdapter
from .local_adapter import LocalKBAdapter
from .qmd_adapter import QmdKBAdapter


def create_kb_adapter(cfg: dict[str, Any] | None, store: Store) -> KBAdapter:
    kb_cfg = (cfg or {}).get("kb") or {}
    backend = (kb_cfg.get("backend") or "local").strip().lower()
    if backend == "qmd":
        return QmdKBAdapter(kb_cfg.get("qmd") or {})
    if backend == "lightrag":
        return LightRagKBAdapter(kb_cfg.get("lightrag") or {})
    if backend in ("http", "http_generic"):
        return HttpKBAdapter(kb_cfg.get("http") or {})
    return LocalKBAdapter(store, kb_cfg=kb_cfg)
