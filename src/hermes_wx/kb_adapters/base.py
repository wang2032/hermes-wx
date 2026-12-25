"""Abstract Knowledge Base Adapter & shared utilities."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..kb_pipeline.chunker import chunk_hierarchical
from ..kb_pipeline.parsers import SUPPORTED_EXTS
from ..kb_pipeline.tokenizer import tokenize


def chunk_markdown(text: str, default_title: str = "", max_chars: int = 550) -> list[tuple[str, str]]:
    """Legacy tuple-returning helper preserved for backward compatibility."""
    items = chunk_hierarchical(text, default_title=default_title, max_chars=max_chars, overlap_chars=0)
    return [(it["title"], it["content"]) for it in items]


def normalize_collections(collections: list[str] | None) -> list[str]:
    clean = [str(c).strip() for c in (collections or []) if str(c).strip()]
    if not clean or "all" in clean or "*" in clean:
        return []
    return clean


class KBAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def search(
        self,
        query: str,
        top_k: int = 4,
        collections: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Search KB and return normalized citation dicts."""

    def ingest_path(self, path_str: str, collection: str = "default", force: bool = False) -> dict[str, Any]:
        raise NotImplementedError(f"{self.name} 不支持直接导入本地路径")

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
        raise NotImplementedError(f"{self.name} 不支持内联文本导入")

    def list_sources(self) -> list[dict[str, Any]]:
        return []

    def delete_source(self, source: str, collection: str = "") -> int:
        return 0

    def health(self) -> dict[str, Any]:
        return {"ok": True, "backend": self.name}


__all__ = ["KBAdapter", "SUPPORTED_EXTS", "chunk_markdown", "normalize_collections", "tokenize"]
