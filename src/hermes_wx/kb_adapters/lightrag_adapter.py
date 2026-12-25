"""HKUDS/LightRAG Knowledge Base Adapter (REST API + workspace isolation)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .base import KBAdapter, normalize_collections


class LightRagKBAdapter(KBAdapter):
    name = "lightrag"

    def __init__(self, cfg: dict[str, Any] | None = None):
        c = cfg or {}
        self.base_url = (c.get("base_url") or "http://127.0.0.1:9621").rstrip("/")
        self.api_key = (c.get("api_key") or "").strip()
        self.mode = (c.get("mode") or "hybrid").strip() or "hybrid"
        self.timeout = float(c.get("timeout_sec") or 20)

    def _req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        workspace: str = "",
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json", "Content-Type": "application/json; charset=utf-8"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if workspace:
            headers["LIGHTRAG-WORKSPACE"] = workspace
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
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
        targets = cols if cols else [""]
        hits: list[dict[str, Any]] = []
        for idx, ws in enumerate(targets):
            res = self._req(
                "POST",
                "/query",
                body={
                    "query": query,
                    "mode": self.mode,
                    "only_need_context": True,
                    "top_k": int(top_k),
                },
                workspace=ws,
            )
            txt = (res.get("response") or res.get("context") or res.get("data") or "").strip()
            if txt:
                hits.append({
                    "id": f"lightrag:{ws or 'default'}:{idx}",
                    "source": f"lightrag://{ws or 'default'}",
                    "title": f"LightRAG ({self.mode})",
                    "collection": ws or "default",
                    "score": 1.0,
                    "content": txt[:2000],
                })
        return hits[: int(top_k)]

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
        ws = "" if collection in ("", "default") else collection
        res = self._req(
            "POST",
            "/documents/text",
            body={"text": text, "description": title or source_name},
            workspace=ws,
        )
        return {"source": source_name, "collection": collection or "default", "chunks": 1, "response": res}

    def health(self) -> dict[str, Any]:
        try:
            res = self._req("GET", "/health")
            return {"ok": True, "backend": self.name, "detail": res}
        except Exception as e:
            return {"ok": False, "backend": self.name, "error": str(e)}
