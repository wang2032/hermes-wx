"""tobi/qmd Knowledge Base Adapter (CLI JSON + collection namespace isolation)."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
from typing import Any

from .base import KBAdapter, normalize_collections


class QmdKBAdapter(KBAdapter):
    name = "qmd"

    def __init__(self, qmd_cfg: dict[str, Any] | None = None):
        c = qmd_cfg or {}
        self.bin_name = (c.get("bin") or "qmd").strip() or "qmd"
        self.mode = (c.get("mode") or "query").strip() or "query"
        if self.mode not in ("query", "search", "vsearch"):
            self.mode = "query"
        self.default_collections = normalize_collections(c.get("collections") or [])
        self.timeout = float(c.get("timeout_sec") or 15)

    def _bin(self) -> str:
        resolved = shutil.which(self.bin_name)
        if not resolved:
            raise FileNotFoundError(f"未找到 qmd 命令: {self.bin_name}")
        return resolved

    def _run(self, args: list[str]) -> str:
        cmd = [self._bin(), *args]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout,
            env=os.environ.copy(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"qmd exited {proc.returncode}: {err[:300]}")
        return proc.stdout or ""

    @staticmethod
    def _parse_hits(raw_out: str, collection_hint: str = "") -> list[dict[str, Any]]:
        txt = raw_out.strip()
        if not txt:
            return []
        data = json.loads(txt)
        items = data.get("results") or data.get("hits") or data.get("items") or [] if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        hits: list[dict[str, Any]] = []
        for idx, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            source = str(it.get("file") or it.get("filepath") or it.get("path") or it.get("source") or f"qmd:{idx}")
            title = str(it.get("title") or pathlib.Path(source).stem)
            col = str(it.get("collection") or collection_hint or "default")
            content = str(it.get("snippet") or it.get("content") or it.get("body") or it.get("text") or "").strip()
            try:
                score = round(float(it.get("score") or 0.0), 4)
            except Exception:
                score = 0.0
            if content:
                hits.append({
                    "id": str(it.get("docid") or it.get("id") or f"{col}:{idx}"),
                    "source": source,
                    "title": title,
                    "collection": col,
                    "score": score,
                    "content": content,
                })
        return hits

    def search(
        self,
        query: str,
        top_k: int = 4,
        collections: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        cols = normalize_collections(collections) or self.default_collections
        all_hits: list[dict[str, Any]] = []
        if cols:
            for col in cols:
                out = self._run([self.mode, query, "--json", "-n", str(int(top_k)), "-c", col])
                all_hits.extend(self._parse_hits(out, collection_hint=col))
        else:
            out = self._run([self.mode, query, "--json", "-n", str(int(top_k))])
            all_hits.extend(self._parse_hits(out))

        # Deduplicate by (source, content) keeping highest score
        dedup: dict[tuple[str, str], dict[str, Any]] = {}
        for h in all_hits:
            k = (h["source"], h["content"])
            if k not in dedup or h["score"] > dedup[k]["score"]:
                dedup[k] = h
        ranked = sorted(dedup.values(), key=lambda x: -float(x.get("score") or 0.0))
        return ranked[: int(top_k)]

    def ingest_path(self, path_str: str, collection: str = "default", force: bool = False) -> dict[str, Any]:
        p = pathlib.Path(path_str).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"路径不存在: {p}")
        target_dir = p if p.is_dir() else p.parent
        col = (collection or "default").strip() or "default"
        try:
            self._run(["collection", "add", str(target_dir), "--name", col])
        except RuntimeError:
            # Collection may already exist; proceed to incremental index update
            pass
        self._run(["update"])
        return {"files": 1, "chunks": 0, "collection": col, "source": str(target_dir), "backend": "qmd"}

    def list_sources(self) -> list[dict[str, Any]]:
        try:
            out = self._run(["collection", "list", "--json"])
            data = json.loads(out) if out.strip() else []
            if isinstance(data, list):
                return [
                    {
                        "source": str(item.get("path") or item.get("name") or ""),
                        "collection": str(item.get("name") or "default"),
                        "chunks": int(item.get("count") or item.get("files") or 0),
                        "updated_at": 0,
                    }
                    for item in data
                    if isinstance(item, dict)
                ]
        except Exception:
            pass
        return []

    def health(self) -> dict[str, Any]:
        available = bool(shutil.which(self.bin_name))
        return {"ok": available, "backend": self.name, "bin": self.bin_name, "available": available}
