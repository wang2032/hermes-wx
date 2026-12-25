"""Generic HTTP Knowledge Base Adapter (AnythingLLM / RAGFlow / custom REST)."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from .base import KBAdapter, normalize_collections


class HttpKBAdapter(KBAdapter):
    name = "http"

    def __init__(self, cfg: dict[str, Any] | None = None):
        c = cfg or {}
        self.search_url = (c.get("search_url") or "").strip()
        self.ingest_url = (c.get("ingest_url") or "").strip()
        self.headers = dict(c.get("headers") or {})
        self.timeout = float(c.get("timeout_sec") or 15)

    def _post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        if not url:
            raise RuntimeError("未配置 HTTP KB URL")
        hdrs = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json", **self.headers}
        req = urllib.request.Request(
            url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=hdrs, method="POST"
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {}

    def search(
        self,
        query: str,
        top_k: int = 4,
        collections: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        cols = normalize_collections(collections)
        res = self._post(self.search_url, {"query": query, "top_k": int(top_k), "collections": cols})
        items = res.get("hits") or res.get("results") or res.get("chunks") or []
        hits: list[dict[str, Any]] = []
        for idx, it in enumerate(items[: int(top_k)]):
            if not isinstance(it, dict):
                continue
            content = str(it.get("content") or it.get("text") or "").strip()
            if not content:
                continue
            hits.append({
                "id": it.get("id") or f"http:{idx}",
                "source": str(it.get("source") or "http-kb"),
                "title": str(it.get("title") or it.get("source") or "HTTP KB"),
                "collection": str(it.get("collection") or (cols[0] if cols else "default")),
                "score": round(float(it.get("score") or 0.0), 4),
                "content": content,
            })
        return hits

    def ingest_inline(
        self,
        source_name: str,
        text: str,
        title: str = "",
        collection: str = "default",
        tags: list[str] | None = None,
        doc_type: str = "markdown",
        force: bool = False,
    ) -> dict[str, Any]:
        res = self._post(
            self.ingest_url,
            {"source": source_name, "title": title or source_name, "text": text, "collection": collection},
        )
        return {"source": source_name, "collection": collection, "chunks": int(res.get("chunks") or 1), "response": res}

    def health(self) -> dict[str, Any]:
        return {"ok": bool(self.search_url), "backend": self.name, "search_url": self.search_url}
