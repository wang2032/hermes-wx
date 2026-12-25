"""Heading-aware hierarchical chunker with sliding-window overlap."""
from __future__ import annotations

import re
from typing import Any


def chunk_hierarchical(
    text: str,
    default_title: str = "",
    max_chars: int = 550,
    overlap_chars: int = 80,
) -> list[dict[str, Any]]:
    lines = (text or "").splitlines()
    sections: list[tuple[str, str, list[str]]] = []
    heading_stack: list[tuple[int, str]] = []
    cur_leaf = default_title
    cur_path = default_title
    buf: list[str] = []

    for ln in lines:
        m = re.match(r"^(#{1,4})\s+(.+?)\s*$", ln)
        if m:
            if buf:
                sections.append((cur_leaf, cur_path, buf))
                buf = []
            lvl = len(m.group(1))
            htitle = m.group(2).strip()
            heading_stack = [(l, t) for l, t in heading_stack if l < lvl]
            heading_stack.append((lvl, htitle))
            cur_leaf = htitle
            cur_path = " > ".join(t for _, t in heading_stack)
        else:
            buf.append(ln)
    if buf:
        sections.append((cur_leaf, cur_path, buf))

    chunks: list[dict[str, Any]] = []
    max_c = max(120, int(max_chars or 550))
    ov = max(0, min(max_c // 2, int(overlap_chars or 0)))

    for leaf, path, sec_lines in sections:
        body = "\n".join(sec_lines).strip()
        if not body:
            continue
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        acc = ""
        for p in paras:
            if len(p) > max_c:
                if acc:
                    chunks.append({"title": leaf, "heading_path": path, "content": acc})
                    acc = ""
                step = max(80, max_c - ov)
                for i in range(0, len(p), step):
                    seg = p[i : i + max_c].strip()
                    if seg:
                        chunks.append({"title": leaf, "heading_path": path, "content": seg})
                    if i + max_c >= len(p):
                        break
                continue
            if acc and len(acc) + len(p) + 2 > max_c:
                chunks.append({"title": leaf, "heading_path": path, "content": acc})
                if ov > 0 and len(acc) > ov:
                    tail = acc[-ov:].lstrip()
                    # Prefer starting overlap on a newline or sentence break
                    nl = tail.find("\n")
                    if 0 <= nl < len(tail) - 10:
                        tail = tail[nl + 1 :].strip()
                    acc = f"{tail}\n\n{p}" if len(tail) + len(p) + 2 <= max_c else p
                else:
                    acc = p
            else:
                acc = f"{acc}\n\n{p}" if acc else p
        if acc:
            chunks.append({"title": leaf, "heading_path": path, "content": acc})

    if not chunks and (text or "").strip():
        chunks.append(
            {"title": default_title, "heading_path": default_title, "content": text.strip()[:max_c]}
        )
    return chunks
