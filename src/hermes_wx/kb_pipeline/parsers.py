"""Multi-format document parsers (.md, .txt, .json, .jsonl, .csv, .sy SiYuan, .pdf)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import pathlib
import re
import shutil
import subprocess
from typing import Any

SUPPORTED_EXTS = {".md", ".markdown", ".txt", ".json", ".jsonl", ".csv", ".sy", ".pdf"}


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _extract_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, flags=re.DOTALL)
    if not m:
        return {}, text
    meta_raw, body = m.group(1), m.group(2)
    meta: dict[str, Any] = {}
    for ln in meta_raw.splitlines():
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        k = k.strip().lower()
        v = v.strip().strip("'\"")
        if k == "tags":
            meta["tags"] = [t.strip() for t in re.split(r"[,，\s]+", v.strip("[]")) if t.strip()]
        elif k in ("title", "name"):
            meta["title"] = v
    return meta, body


def _siyuan_node_text(node: dict[str, Any]) -> str:
    parts: list[str] = []
    if node.get("Data"):
        parts.append(str(node["Data"]))
    for ch in node.get("Children") or []:
        if isinstance(ch, dict):
            parts.append(_siyuan_node_text(ch))
    return "".join(parts)


def _parse_siyuan_sy(raw: str, default_title: str) -> tuple[str, str]:
    doc = json.loads(raw)
    props = doc.get("Properties") or {}
    title = str(props.get("title") or default_title).strip() or default_title
    lines: list[str] = []

    def walk(node: dict[str, Any]):
        ntype = node.get("Type") or ""
        if ntype == "NodeHeading":
            lvl = max(1, min(4, int(node.get("HeadingLevel") or 1)))
            txt = _siyuan_node_text(node).strip()
            if txt:
                lines.append(f"{'#' * lvl} {txt}")
            return
        if ntype == "NodeParagraph":
            txt = _siyuan_node_text(node).strip()
            if txt:
                lines.append(txt)
            return
        if ntype == "NodeCodeBlock":
            txt = _siyuan_node_text(node).strip()
            if txt:
                lines.append(f"```\n{txt}\n```")
            return
        if ntype == "NodeListItem":
            txt = _siyuan_node_text(node).strip()
            if txt:
                lines.append(f"- {txt}")
            return
        for ch in node.get("Children") or []:
            if isinstance(ch, dict):
                walk(ch)

    walk(doc)
    md = "\n\n".join(lines).strip()
    return title, md


def _parse_json_doc(raw: str, default_title: str, is_jsonl: bool = False) -> str:
    if is_jsonl:
        items = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
    else:
        obj = json.loads(raw)
        items = obj if isinstance(obj, list) else [obj]

    blocks: list[str] = []
    for idx, it in enumerate(items, 1):
        if isinstance(it, dict):
            q = it.get("question") or it.get("q") or it.get("title") or ""
            a = it.get("answer") or it.get("a") or it.get("content") or it.get("text") or ""
            if q or a:
                head = f"## {q or f'条目 {idx}'}"
                body = str(a) if a else json.dumps(it, ensure_ascii=False, indent=2)
                blocks.append(f"{head}\n{body}")
            else:
                lines = [f"- **{k}**: {v}" for k, v in it.items()]
                blocks.append(f"## {default_title} #{idx}\n" + "\n".join(lines))
        else:
            blocks.append(str(it))
    return "\n\n".join(blocks).strip()


def _parse_csv_doc(raw: str, default_title: str) -> str:
    reader = csv.DictReader(io.StringIO(raw))
    blocks: list[str] = []
    for idx, row in enumerate(reader, 1):
        pairs = [f"- **{k}**: {v}" for k, v in row.items() if k and (v or "").strip()]
        if pairs:
            blocks.append(f"## {default_title} #{idx}\n" + "\n".join(pairs))
    return "\n\n".join(blocks).strip() or raw


def _parse_pdf_file(path: pathlib.Path) -> str:
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        proc = subprocess.run([pdftotext, "-layout", str(path), "-"], capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    try:
        import pypdf  # type: ignore[import-not-found]

        reader = pypdf.PdfReader(str(path))
        return "\n\n".join((p.extract_text() or "").strip() for p in reader.pages).strip()
    except ImportError:
        raise RuntimeError(f"解析 PDF 需要系统安装 pdftotext (poppler) 或 pypdf: {path.name}")


def parse_document_text(
    raw: str,
    ext: str = ".md",
    default_title: str = "document",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    ext_l = (ext or ".md").lower()
    title = default_title
    doc_tags = list(tags or [])
    doc_type = "markdown"
    markdown = raw

    if ext_l in (".md", ".markdown"):
        meta, body = _extract_frontmatter(raw)
        if meta.get("title"):
            title = str(meta["title"])
        if meta.get("tags"):
            doc_tags = list(dict.fromkeys([*doc_tags, *meta["tags"]]))
        markdown = body
        doc_type = "markdown"
    elif ext_l == ".txt":
        doc_type = "text"
    elif ext_l == ".sy":
        title, markdown = _parse_siyuan_sy(raw, default_title)
        doc_type = "siyuan"
    elif ext_l in (".json", ".jsonl"):
        markdown = _parse_json_doc(raw, default_title, is_jsonl=(ext_l == ".jsonl"))
        doc_type = "json"
    elif ext_l == ".csv":
        markdown = _parse_csv_doc(raw, default_title)
        doc_type = "csv"

    return {
        "title": title,
        "doc_type": doc_type,
        "tags": doc_tags,
        "markdown": (markdown or "").strip(),
        "content_hash": sha256_text(raw),
    }


def parse_document_file(path: pathlib.Path) -> dict[str, Any]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        text = _parse_pdf_file(path)
        return {
            "title": path.stem,
            "doc_type": "pdf",
            "tags": [],
            "markdown": text,
            "content_hash": sha256_text(text),
        }
    raw = path.read_text(encoding="utf-8", errors="replace")
    return parse_document_text(raw, ext=ext, default_title=path.stem)
