"""Hybrid Knowledge Base Adapter: SQLite FTS5 + Optional Vector Embeddings + RRF Fusion."""
from __future__ import annotations

import json
import pathlib
from typing import Any

from ..kb_pipeline.chunker import chunk_hierarchical
from ..kb_pipeline.embeddings import EmbeddingClient, cosine_similarity
from ..kb_pipeline.parsers import SUPPORTED_EXTS, parse_document_file, parse_document_text
from ..kb_pipeline.tokenizer import tokenize
from ..store import Store
from .base import KBAdapter, normalize_collections

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "history", "temp", ".pytest_cache"}


class LocalKBAdapter(KBAdapter):
    name = "local"

    def __init__(self, store: Store, kb_cfg: dict[str, Any] | None = None):
        self.store = store
        self.kb_cfg = kb_cfg or {}
        self.chunk_max_chars = int(self.kb_cfg.get("chunk_max_chars") or 550)
        self.chunk_overlap_chars = int(self.kb_cfg.get("chunk_overlap_chars") or 80)
        self.neighbor_window = int(self.kb_cfg.get("neighbor_window") if self.kb_cfg.get("neighbor_window") is not None else 1)
        self.embedder = EmbeddingClient(self.kb_cfg)

    def _attach_embeddings(self, chunks: list[dict[str, Any]]) -> bool:
        if not chunks or not self.embedder.is_ready():
            return False
        try:
            vecs = self.embedder.embed_texts(
                [f"{c.get('heading_path') or c.get('title') or ''}\n{c.get('content') or ''}" for c in chunks]
            )
            if len(vecs) == len(chunks):
                for c, v in zip(chunks, vecs):
                    c["embedding"] = v
                return True
        except Exception:
            pass
        return False

    def ingest_path(self, path_str: str, collection: str = "default", force: bool = False) -> dict[str, Any]:
        p = pathlib.Path(path_str).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"路径不存在: {p}")

        col = (collection or "default").strip() or "default"
        if p.is_file():
            files = [p]
        else:
            files = [
                f
                for f in sorted(p.rglob("*"))
                if f.is_file()
                and f.suffix.lower() in SUPPORTED_EXTS
                and not any(part in SKIP_DIRS for part in f.relative_to(p).parts)
            ]

        total_chunks = 0
        skipped = 0
        imported: list[dict[str, Any]] = []
        for f in files:
            try:
                parsed = parse_document_file(f)
            except Exception as e:
                imported.append({"source": str(f), "collection": col, "chunks": 0, "error": str(e)})
                continue
            if not parsed["markdown"]:
                continue
            existing = self.store.get_kb_document(str(f), collection=col)
            if not force and existing and existing.get("content_hash") == parsed["content_hash"]:
                skipped += 1
                imported.append({
                    "source": str(f),
                    "collection": col,
                    "chunks": existing.get("chunk_count", 0),
                    "skipped": True,
                })
                continue

            chunks = chunk_hierarchical(
                parsed["markdown"],
                default_title=parsed["title"],
                max_chars=self.chunk_max_chars,
                overlap_chars=self.chunk_overlap_chars,
            )
            self._attach_embeddings(chunks)
            doc = self.store.upsert_kb_document(
                source=str(f),
                collection=col,
                title=parsed["title"],
                doc_type=parsed["doc_type"],
                content_hash=parsed["content_hash"],
                tags=parsed["tags"],
                chunks=chunks,
            )
            n = int(doc["chunk_count"])
            total_chunks += n
            imported.append({
                "source": str(f),
                "doc_id": doc["id"],
                "doc_type": doc["doc_type"],
                "collection": col,
                "chunks": n,
            })
        return {
            "files": len(imported),
            "skipped": skipped,
            "chunks": total_chunks,
            "collection": col,
            "items": imported,
        }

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
        col = (collection or "default").strip() or "default"
        ext = pathlib.Path(source_name).suffix.lower() or ".md"
        parsed = parse_document_text(
            text, ext=ext, default_title=title or source_name, tags=tags
        )
        if doc_type and parsed["doc_type"] == "markdown" and doc_type != "markdown":
            parsed["doc_type"] = doc_type

        existing = self.store.get_kb_document(source_name, collection=col)
        if not force and existing and existing.get("content_hash") == parsed["content_hash"]:
            return {
                "source": source_name,
                "doc_id": existing["id"],
                "collection": col,
                "chunks": int(existing.get("chunk_count") or 0),
                "skipped": True,
            }

        chunks = chunk_hierarchical(
            parsed["markdown"],
            default_title=parsed["title"],
            max_chars=self.chunk_max_chars,
            overlap_chars=self.chunk_overlap_chars,
        )
        self._attach_embeddings(chunks)
        doc = self.store.upsert_kb_document(
            source=source_name,
            collection=col,
            title=parsed["title"],
            doc_type=parsed["doc_type"],
            content_hash=parsed["content_hash"],
            tags=parsed["tags"],
            chunks=chunks,
        )
        return {
            "source": source_name,
            "doc_id": doc["id"],
            "doc_type": doc["doc_type"],
            "collection": col,
            "chunks": int(doc["chunk_count"]),
        }

    def search(
        self,
        query: str,
        top_k: int = 4,
        collections: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        q_tokens = tokenize(query)
        q_lower = (query or "").strip().lower()
        if not q_tokens and not q_lower:
            return []

        cols = normalize_collections(collections)
        pool_limit = max(24, int(top_k) * 6)

        # Lane 1: SQLite FTS5 inverted-index BM25
        fts_rows = self.store.search_kb_fts(query, collections=cols, limit=pool_limit)
        candidates: dict[int, dict[str, Any]] = {}
        fts_ranks: dict[int, int] = {}
        bm25_scores: dict[int, float] = {}
        for rank, row in enumerate(fts_rows, 1):
            cid = int(row["id"])
            candidates[cid] = row
            fts_ranks[cid] = rank
            # FTS5 bm25() returns negative values where more negative = stronger match
            bm25_scores[cid] = round(max(0.0, -float(row.get("fts_rank") or 0.0)), 4)

        # Lane 2: Vector cosine similarity (when query embedding + stored vectors exist)
        vec_ranks: dict[int, int] = {}
        vec_scores: dict[int, float] = {}
        if self.embedder.is_ready():
            try:
                q_vecs = self.embedder.embed_texts([query])
                if q_vecs:
                    qv = q_vecs[0]
                    scored_vecs: list[tuple[float, dict[str, Any]]] = []
                    for row in self.store.all_kb_chunks(collections=cols):
                        ej = row.get("embedding_json") or ""
                        if not ej:
                            continue
                        try:
                            dv = json.loads(ej)
                        except Exception:
                            continue
                        sim = cosine_similarity(qv, dv)
                        if sim > 0.15:
                            scored_vecs.append((sim, row))
                    scored_vecs.sort(key=lambda x: -x[0])
                    for rank, (sim, row) in enumerate(scored_vecs[:pool_limit], 1):
                        cid = int(row["id"])
                        candidates.setdefault(cid, row)
                        vec_ranks[cid] = rank
                        vec_scores[cid] = round(sim, 4)
            except Exception:
                pass

        if not candidates:
            return []

        # Lane 3: RRF Fusion + exact phrase & coverage boost
        q_set = set(q_tokens)
        scored: list[tuple[float, dict[str, Any]]] = []
        for cid, row in candidates.items():
            rrf = 0.0
            if cid in fts_ranks:
                rrf += 1.0 / (60.0 + fts_ranks[cid])
            if cid in vec_ranks:
                rrf += 1.0 / (60.0 + vec_ranks[cid])

            content_l = (row.get("content") or "").lower()
            title_l = f"{row.get('title') or ''} {row.get('heading_path') or ''}".lower()
            boost = 0.0
            if q_lower and q_lower in content_l:
                boost += 0.025
            if q_lower and q_lower in title_l:
                boost += 0.015
            if q_set:
                row_toks = set(tokenize(f"{title_l} {content_l}"))
                boost += 0.01 * (len(q_set & row_toks) / max(1, len(q_set)))

            # Scale to familiar human-readable score (~0.5 - 10.0) while preserving strict RRF ordering
            final_score = round((rrf + boost) * 100.0, 3)
            scored.append((final_score, row))

        scored.sort(key=lambda x: -x[0])

        # Per-document diversity cap (max 2 chunks per doc if other docs exist)
        per_doc_cap = 2
        selected: list[tuple[float, dict[str, Any]]] = []
        deferred: list[tuple[float, dict[str, Any]]] = []
        doc_counts: dict[int, int] = {}
        for item in scored:
            doc_id = int(item[1].get("doc_id") or 0)
            if doc_id and doc_counts.get(doc_id, 0) >= per_doc_cap:
                deferred.append(item)
                continue
            doc_counts[doc_id] = doc_counts.get(doc_id, 0) + 1
            selected.append(item)
            if len(selected) >= int(top_k):
                break
        if len(selected) < int(top_k):
            for item in deferred:
                selected.append(item)
                if len(selected) >= int(top_k):
                    break

        hits: list[dict[str, Any]] = []
        for s, c in selected[: int(top_k)]:
            cid = int(c["id"])
            doc_id = int(c.get("doc_id") or 0)
            cidx = int(c.get("chunk_index") or 0)
            neighbors = (
                self.store.neighbor_chunks(doc_id, cidx, window=self.neighbor_window)
                if doc_id and self.neighbor_window > 0
                else []
            )
            before = [n["content"][:160] for n in neighbors if int(n["chunk_index"]) < cidx]
            after = [n["content"][:160] for n in neighbors if int(n["chunk_index"]) > cidx]
            hits.append({
                "id": cid,
                "doc_id": doc_id,
                "source": c["source"],
                "title": c["title"],
                "heading_path": c.get("heading_path") or c["title"],
                "collection": c.get("collection") or "default",
                "score": s,
                "bm25_score": bm25_scores.get(cid, 0.0),
                "vec_score": vec_scores.get(cid, 0.0),
                "content": c["content"],
                "neighbor_before": before,
                "neighbor_after": after,
            })
        return hits

    def list_sources(self) -> list[dict[str, Any]]:
        return self.store.list_kb_sources()

    def delete_source(self, source: str, collection: str = "") -> int:
        return self.store.delete_kb_source(source, collection=collection)

    def health(self) -> dict[str, Any]:
        st = self.store.stats()
        mode = "hybrid-fts5+vec" if self.embedder.is_ready() else "hybrid-fts5"
        return {
            "ok": True,
            "backend": mode,
            "docs": st.get("kb_docs", 0),
            "chunks": st.get("kb_chunks", 0),
            "vectors": st.get("kb_vectors", 0),
            "embeddings_enabled": self.embedder.is_ready(),
        }
