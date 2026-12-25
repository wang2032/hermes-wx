"""Zero-dependency CJK bigram + alphanumeric tokenizer for FTS5 and BM25."""
from __future__ import annotations

import re


def tokenize(text: str) -> list[str]:
    s = (text or "").lower()
    tokens: list[str] = []
    tokens.extend(re.findall(r"[a-z0-9_]{2,}", s))
    for seg in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
            tokens.extend(list(seg))
    return tokens


def tokenize_for_fts(text: str) -> str:
    """Space-delimited tokens suitable for SQLite FTS5 indexing."""
    return " ".join(tokenize(text))


def build_fts_query(query: str) -> str:
    """Build a safe FTS5 OR query from user input."""
    toks = list(dict.fromkeys(tokenize(query)))
    if not toks:
        return ""
    # Quote each token to prevent FTS5 syntax errors on operators/keywords
    escaped = ['"' + t.replace('"', "") + '"' for t in toks[:32] if t.replace('"', "")]
    return " OR ".join(escaped)
