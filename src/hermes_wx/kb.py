"""Knowledge Base facade (Ingestion pipeline, Hybrid FTS5+Vector RRF, External Adapters, Namespace ACL)."""
from __future__ import annotations

from typing import Any

from .kb_adapters import create_kb_adapter
from .kb_adapters.base import SUPPORTED_EXTS, chunk_markdown
from .kb_adapters.local_adapter import LocalKBAdapter
from .kb_pipeline.embeddings import EmbeddingClient
from .kb_pipeline.tokenizer import tokenize as _tokenize
from .store import Store

__all__ = [
    "SUPPORTED_EXTS",
    "chunk_markdown",
    "_tokenize",
    "ingest_path",
    "ingest_inline",
    "search_kb",
    "search_with_meta",
    "list_sources",
    "delete_source",
    "reindex_kb",
    "kb_health",
]


def ingest_path(
    store: Store,
    path_str: str,
    collection: str = "default",
    cfg: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    kb_cfg = (cfg or {}).get("kb") or {}
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    try:
        return adapter.ingest_path(path_str, collection=collection, force=force)
    except NotImplementedError:
        return LocalKBAdapter(store, kb_cfg=kb_cfg).ingest_path(path_str, collection=collection, force=force)


def ingest_inline(
    store: Store,
    source_name: str,
    text: str,
    title: str = "",
    collection: str = "default",
    cfg: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    doc_type: str = "markdown",
    force: bool = False,
) -> dict[str, Any]:
    kb_cfg = (cfg or {}).get("kb") or {}
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    try:
        return adapter.ingest_inline(
            source_name, text, title=title, collection=collection, tags=tags, doc_type=doc_type, force=force
        )
    except NotImplementedError:
        return LocalKBAdapter(store, kb_cfg=kb_cfg).ingest_inline(
            source_name, text, title=title, collection=collection, tags=tags, doc_type=doc_type, force=force
        )


def search_with_meta(
    store: Store,
    query: str,
    top_k: int = 4,
    collections: list[str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kb_cfg = (cfg or {}).get("kb") or {}
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    fallback = bool(kb_cfg.get("fallback_to_local", True))
    try:
        hits = adapter.search(query, top_k=top_k, collections=collections)
        backend_label = adapter.health().get("backend") if adapter.name == "local" else adapter.name
        return {"hits": hits, "backend": backend_label or adapter.name, "error": ""}
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        if fallback and adapter.name != "local":
            local = LocalKBAdapter(store, kb_cfg=kb_cfg)
            hits = local.search(query, top_k=top_k, collections=collections)
            return {"hits": hits, "backend": f"{local.health().get('backend')} (fallback)", "error": err}
        return {"hits": [], "backend": adapter.name, "error": err}


def search_kb(
    store: Store,
    query: str,
    top_k: int = 4,
    collections: list[str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    return search_with_meta(store, query, top_k=top_k, collections=collections, cfg=cfg)["hits"]


def list_sources(store: Store, cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    if adapter.name == "local":
        return adapter.list_sources()
    ext = adapter.list_sources()
    return ext if ext else LocalKBAdapter(store).list_sources()


def delete_source(
    store: Store, source: str, collection: str = "", cfg: dict[str, Any] | None = None
) -> int:
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    deleted = adapter.delete_source(source, collection=collection)
    if adapter.name != "local":
        deleted += LocalKBAdapter(store).delete_source(source, collection=collection)
    return deleted


def reindex_kb(store: Store, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    fts_count = store.rebuild_fts()
    kb_cfg = (cfg or {}).get("kb") or {}
    embedder = EmbeddingClient(kb_cfg)
    embedded = 0
    if embedder.is_ready():
        missing = [c for c in store.all_kb_chunks() if not c.get("embedding_json")]
        if missing:
            vecs = embedder.embed_texts(
                [f"{c.get('heading_path') or c.get('title') or ''}\n{c.get('content') or ''}" for c in missing]
            )
            for c, v in zip(missing, vecs):
                store.update_chunk_embedding(int(c["id"]), v)
                embedded += 1
    return {"ok": True, "fts_indexed": fts_count, "embeddings_updated": embedded}


def kb_health(store: Store, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    adapter = create_kb_adapter(cfg, store) if cfg else LocalKBAdapter(store)
    return adapter.health()
