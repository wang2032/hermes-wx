"""Optional OpenAI-compatible Embeddings client & pure-Python cosine similarity."""
from __future__ import annotations

import json
import math
import os
import urllib.request
from typing import Any


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 0 else 0.0


class EmbeddingClient:
    def __init__(self, kb_cfg: dict[str, Any] | None = None):
        ecfg = ((kb_cfg or {}).get("embeddings") or {})
        self.enabled = bool(ecfg.get("enabled", False))
        self.base_url = (
            ecfg.get("base_url") or os.environ.get("HERMES_WX_EMBED_URL") or ""
        ).rstrip("/")
        self.api_key = (
            ecfg.get("api_key") or os.environ.get("HERMES_WX_EMBED_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        ).strip()
        self.model = (ecfg.get("model") or "text-embedding-3-small").strip()
        self.timeout = float(ecfg.get("timeout_sec") or 15.0)

    def is_ready(self) -> bool:
        return self.enabled and bool(self.base_url) and bool(self.api_key)

    def embed_texts(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        if not self.is_ready() or not texts:
            return []
        url = self.base_url + "/embeddings"
        out: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            batch = [t[:8000] for t in texts[i : i + batch_size]]
            payload = {"model": self.model, "input": batch}
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
            out.extend([list(map(float, it["embedding"])) for it in items])
        return out
