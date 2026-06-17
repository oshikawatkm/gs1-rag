"""GS1 RAG core: chunking, embedding, ChromaDB storage and search.

Knowledge lives in ``data/md/`` as Markdown/plain-text files whose names follow
the convention ``standard_version_content.md`` (e.g. ``epcis_2.0_spec.md``).
The leading ``standard`` and ``version`` tokens become chunk metadata so that
retrieval can be filtered/attributed by standard and edition — the single most
important guard against mixing up GS1 standard versions.

Public API
----------
chunk_text(text)              -> list[dict]   heading-aware chunks (with overlap)
embed(texts, ...)             -> list[list]   sentence-transformers embeddings
ingest(paths=None, ...)       -> int          (re)index files into ChromaDB
search(query, k=5, ...)       -> list[dict]   nearest chunks + metadata + distance
parse_filename(path)          -> (std, ver, content)
"""
from __future__ import annotations

import glob
import hashlib
import os
import re
from pathlib import Path
from typing import Optional

# Heavy deps (chromadb, sentence_transformers) are imported lazily inside the
# functions that need them so that simply importing this module — e.g. from the
# MCP server at startup — stays cheap and does not trigger a model download.

DATA_DIR = Path(os.environ.get("GS1_RAG_DATA", Path(__file__).resolve().parent / "data"))
MD_DIR = DATA_DIR / "md"
CHROMA_DIR = DATA_DIR / "chroma"
COLLECTION = os.environ.get("GS1_RAG_COLLECTION", "gs1")

# bge-m3 is the default: verified far better than multilingual-e5-base on this
# JA-query / EN-spec corpus (Step 7 domain retrieval: 6/8 vs 3/8 — e5-base let
# the Japanese pilot doc dominate unrelated English-spec queries). e5-base is
# lighter and remains selectable via GS1_EMBED_MODEL=intfloat/multilingual-e5-base.
DEFAULT_MODEL = os.environ.get("GS1_EMBED_MODEL", "BAAI/bge-m3")

# Chunking knobs (characters, not tokens — good enough and model-agnostic).
MAX_CHARS = int(os.environ.get("GS1_CHUNK_MAX", "1200"))
OVERLAP = int(os.environ.get("GS1_CHUNK_OVERLAP", "150"))


# --------------------------------------------------------------------------- #
# Filenames -> metadata
# --------------------------------------------------------------------------- #
def parse_filename(path: str | Path) -> tuple[str, str, str]:
    """``epcis_2.0_spec.md`` -> ("epcis", "2.0", "spec")."""
    stem = Path(path).stem
    parts = stem.split("_", 2)
    standard = parts[0] if parts else stem
    version = parts[1] if len(parts) > 1 else "unknown"
    content = parts[2] if len(parts) > 2 else ""
    return standard, version, content


# --------------------------------------------------------------------------- #
# Chunking
# --------------------------------------------------------------------------- #
_HEADING_RE = re.compile(r"^#{1,6}\s")


def chunk_text(text: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[dict]:
    """Split Markdown into heading-scoped chunks with character overlap.

    Sections are delimited by Markdown headings; the current heading is carried
    as the ``heading`` field so each chunk knows the section it came from. Long
    sections are sliced into ``max_chars`` windows with ``overlap`` carry-over.
    """
    lines = text.splitlines()
    sections: list[tuple[str, str]] = []
    cur_heading = ""
    cur: list[str] = []
    for line in lines:
        if _HEADING_RE.match(line):
            if cur:
                sections.append((cur_heading, "\n".join(cur)))
            cur_heading = line.lstrip("#").strip()
            cur = [line]
        else:
            cur.append(line)
    if cur:
        sections.append((cur_heading, "\n".join(cur)))

    chunks: list[dict] = []
    for heading, body in sections:
        body = body.strip()
        if not body:
            continue
        if len(body) <= max_chars:
            chunks.append({"heading": heading, "text": body})
            continue
        start = 0
        step = max(1, max_chars - overlap)
        while start < len(body):
            piece = body[start : start + max_chars].strip()
            if piece:
                chunks.append({"heading": heading, "text": piece})
            start += step
    return chunks


# --------------------------------------------------------------------------- #
# Embedding
# --------------------------------------------------------------------------- #
_model_cache: dict[str, object] = {}


def _get_model(name: str):
    if name not in _model_cache:
        from sentence_transformers import SentenceTransformer  # lazy

        _model_cache[name] = SentenceTransformer(name)
    return _model_cache[name]


def _is_e5(name: str) -> bool:
    return "e5" in name.lower()


def embed(texts: list[str], model: str = DEFAULT_MODEL, kind: str = "passage") -> list[list[float]]:
    """Embed texts. e5 models require ``query:``/``passage:`` prefixes; others not."""
    m = _get_model(model)
    if _is_e5(model):
        texts = [f"{kind}: {t}" for t in texts]
    vecs = m.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return [v.tolist() for v in vecs]


# --------------------------------------------------------------------------- #
# Vector store
# --------------------------------------------------------------------------- #
def _collection():
    import chromadb  # lazy

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    # Cosine matches the normalized embeddings we produce above.
    return client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def ingest(paths: Optional[list[str]] = None, model: str = DEFAULT_MODEL) -> int:
    """(Re)index Markdown/txt files into ChromaDB. Idempotent via stable ids."""
    if paths is None:
        paths = sorted(glob.glob(str(MD_DIR / "*.md")) + glob.glob(str(MD_DIR / "*.txt")))
    if not paths:
        print(f"[ingest] no files in {MD_DIR} — run gs1_ingest.py first")
        return 0

    col = _collection()
    total = 0
    for path in paths:
        standard, version, content = parse_filename(path)
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        chunks = chunk_text(text)
        if not chunks:
            print(f"[ingest] {Path(path).name}: 0 chunks (empty?) — skipped")
            continue

        ids, docs, metas = [], [], []
        for i, ch in enumerate(chunks):
            ids.append(hashlib.sha1(f"{Path(path).name}:{i}".encode()).hexdigest())
            docs.append(ch["text"])
            metas.append(
                {
                    "source": Path(path).name,
                    "standard": standard,
                    "version": version,
                    "content": content,
                    "heading": ch["heading"],
                    "chunk": i,
                }
            )
        embs = embed(docs, model, kind="passage")
        col.upsert(ids=ids, documents=docs, embeddings=embs, metadatas=metas)
        total += len(ids)
        print(f"[ingest] {Path(path).name}: {len(ids)} chunks  ({standard} {version})")

    print(f"[ingest] done — {total} chunks across {len(paths)} file(s)")
    return total


def search(
    query: str,
    k: int = 5,
    model: str = DEFAULT_MODEL,
    where: Optional[dict] = None,
) -> list[dict]:
    """Return the ``k`` nearest chunks. ``where`` filters on metadata, e.g.
    ``{"standard": "epcis"}`` or ``{"version": "2.0"}``."""
    col = _collection()
    q = embed([query], model, kind="query")
    res = col.query(query_embeddings=q, n_results=k, where=where)
    out: list[dict] = []
    if not res.get("ids") or not res["ids"][0]:
        return out
    for i in range(len(res["ids"][0])):
        out.append(
            {
                "text": res["documents"][0][i],
                "metadata": res["metadatas"][0][i],
                "distance": res["distances"][0][i],
            }
        )
    return out


# --------------------------------------------------------------------------- #
# CLI: `python gs1_rag.py ingest` / `python gs1_rag.py search "<query>"`
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "ingest"
    if cmd == "ingest":
        ingest()
    elif cmd == "search":
        if len(sys.argv) < 3:
            print('usage: python gs1_rag.py search "your question"')
            sys.exit(1)
        for hit in search(" ".join(sys.argv[2:]), k=5):
            m = hit["metadata"]
            print(f"\n— {m['standard']} {m['version']} / {m['source']}  (d={hit['distance']:.3f})")
            print(f"  [{m['heading']}]")
            print("  " + hit["text"][:300].replace("\n", "\n  "))
    else:
        print(f"unknown command: {cmd!r} (use 'ingest' or 'search')")
