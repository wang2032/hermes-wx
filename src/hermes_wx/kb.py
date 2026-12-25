"""Local Knowledge Base (Markdown/TXT/JSON chunking + Chinese/English hybrid BM25-style retrieval)."""
from __future__ import annotations

import math
import pathlib
import re
from collections import Counter
from typing import Any

from .store import Store

SUPPORTED_EXTS = {".md", ".markdown", ".txt", ".json", ".csv"}


def _tokenize(text: str) -> list[str]:
    s = (text or "").lower()
    tokens: list[str] = []
    # Alphanumeric words
    tokens.extend(re.findall(r"[a-z0-9_]{2,}", s))
    # CJK characters + 2-char bigrams for solid Chinese phrase matching
    for seg in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
            tokens.extend(list(seg))
    return tokens


def chunk_markdown(text: str, default_title: str = "", max_chars: int = 550) -> list[tuple[str, str]]:
    lines = text.splitlines()
    sections: list[tuple[str, list[str]]] = []
    cur_title = default_title
    buf: list[str] = []

    for ln in lines:
        m = re.match(r"^(#{1,4})\s+(.+?)\s*$", ln)
        if m:
            if buf:
                sections.append((cur_title, buf))
                buf = []
            cur_title = m.group(2)
        else:
            buf.append(ln)
    if buf:
        sections.append((cur_title, buf))

    chunks: list[tuple[str, str]] = []
    for title, sec_lines in sections:
        body = "\n".join(sec_lines).strip()
        if not body:
            continue
        paras = re.split(r"\n\s*\n", body)
        acc = ""
        for p in paras:
            p = p.strip()
            if not p:
                continue
            if acc and len(acc) + len(p) + 2 > max_chars:
                chunks.append((title, acc))
                acc = p
            else:
                acc = (acc + "\n\n" + p) if acc else p
        if acc:
            chunks.append((title, acc))
    if not chunks and text.strip():
        chunks.append((default_title, text.strip()[:max_chars]))
    return chunks


def ingest_path(store: Store, path_str: str) -> dict[str, Any]:
    p = pathlib.Path(path_str).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"路径不存在: {p}")

    files = [p] if p.is_file() else [
        f for f in sorted(p.rglob("*")) if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
    ]
    total_chunks = 0
    imported: list[dict[str, Any]] = []
    for f in files:
        raw = f.read_text(encoding="utf-8", errors="replace")
        chunks = chunk_markdown(raw, default_title=f.stem)
        n = store.replace_kb_source(str(f), chunks)
        total_chunks += n
        imported.append({"source": str(f), "chunks": n})
    return {"files": len(imported), "chunks": total_chunks, "items": imported}


def ingest_inline(store: Store, source_name: str, text: str, title: str = "") -> dict[str, Any]:
    chunks = chunk_markdown(text, default_title=title or source_name)
    n = store.replace_kb_source(source_name, chunks)
    return {"source": source_name, "chunks": n}


def search_kb(store: Store, query: str, top_k: int = 4) -> list[dict[str, Any]]:
    q_tokens = _tokenize(query)
    if not q_tokens:
        return []
    chunks = store.all_kb_chunks()
    if not chunks:
        return []

    doc_tokens = [_tokenize(f"{c['title']} {c['content']}") for c in chunks]
    N = len(chunks)
    df: Counter[str] = Counter()
    for toks in doc_tokens:
        df.update(set(toks))

    avg_dl = sum(len(t) for t in doc_tokens) / max(1, N)
    k1, b = 1.4, 0.75
    scored: list[tuple[float, dict[str, Any]]] = []
    q_lower = query.strip().lower()

    for c, toks in zip(chunks, doc_tokens):
        if not toks:
            continue
        tf = Counter(toks)
        dl = len(toks)
        score = 0.0
        for qt in set(q_tokens):
            f = tf.get(qt, 0)
            if not f:
                continue
            idf = math.log(1.0 + (N - df[qt] + 0.5) / (df[qt] + 0.5))
            score += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avg_dl))
        # Exact substring boost
        if q_lower and q_lower in c["content"].lower():
            score += 3.0
        if score > 0:
            scored.append((round(score, 3), c))

    scored.sort(key=lambda x: -x[0])
    return [
        {
            "id": c["id"],
            "source": c["source"],
            "title": c["title"],
            "score": s,
            "content": c["content"],
        }
        for s, c in scored[: int(top_k)]
    ]
