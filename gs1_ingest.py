"""Collect bucket ① sources and convert them to versioned Markdown.

This is handoff Step 2 ("収集してテキスト化"): fetch each URL listed in
``sources.yaml``, extract the main content, and write
``data/md/<standard>_<version>_<content>.md`` ready for ``gs1_rag.ingest()``.

  python gs1_ingest.py list                 # show planned outputs
  python gs1_ingest.py fetch                # download + convert everything
  python gs1_ingest.py fetch --only tds_2.3_spec epcis_2.0_spec
  python gs1_ingest.py fetch --force        # re-fetch even if .md exists

HTML -> Markdown via trafilatura (boilerplate-stripping main-content extractor).
PDF  -> text via pypdf. Raw downloads are cached under data/raw/ so re-runs are
cheap and you can re-convert without re-downloading.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from gs1_rag import MD_DIR, DATA_DIR

RAW_DIR = DATA_DIR / "raw"
SOURCES_FILE = Path(__file__).resolve().parent / "sources.yaml"

# Many GS1 hosts (gs1.org, ref.gs1.org) 403 non-browser User-Agents, so present
# as a normal browser. Single polite pass, results cached under data/raw/.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/pdf,application/xhtml+xml,*/*",
    "Accept-Language": "ja,en;q=0.8",
}
TIMEOUT = 60
SHORT_TEXT_WARN = 500  # chars; below this an HTML page is probably a landing page


def _name(s: dict) -> str:
    return f"{s['standard']}_{s['version']}_{s['content']}"


def load_sources() -> list[dict]:
    data = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8"))
    srcs = data.get("sources", [])
    for s in srcs:
        for key in ("standard", "version", "content", "type", "url"):
            if key not in s:
                raise ValueError(f"source missing '{key}': {s}")
    return srcs


def _download(url: str) -> tuple[bytes, str]:
    """Return (body, content_type). Caller decides format from both."""
    import requests

    resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.content, resp.headers.get("Content-Type", "").lower()


def _detect_format(blob: bytes, content_type: str, hint: str) -> str:
    """Decide 'pdf' vs 'html' from real bytes/headers, overriding the yaml hint.

    Necessary because ref.gs1.org/standards/* serve application/pdf directly even
    though they look like HTML landing-page URLs.
    """
    if blob[:5] == b"%PDF-" or "application/pdf" in content_type:
        return "pdf"
    if "html" in content_type or blob[:1] == b"<":
        return "html"
    return hint  # fall back to the declared type


def _html_to_md(html: bytes, url: str) -> str:
    import trafilatura

    text = html.decode("utf-8", errors="replace")
    md = trafilatura.extract(
        text,
        url=url,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        favor_recall=True,
    )
    if md:
        return md
    # Fallback: strip boilerplate with lxml when trafilatura finds no article.
    from lxml import html as lh

    doc = lh.fromstring(text)
    for bad in doc.xpath("//script|//style|//nav|//header|//footer|//noscript"):
        bad.getparent().remove(bad)
    import re

    body = doc.xpath("//body")
    raw = (body[0] if body else doc).text_content()
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", raw)).strip()


def _pdf_to_text(pdf: bytes) -> str:
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception as exc:  # noqa: BLE001 — one bad page shouldn't kill the doc
            pages.append(f"[page extraction failed: {exc}]")
    return "\n\n".join(pages)


def _front_matter(s: dict) -> str:
    return (
        f"<!-- gs1-rag source\n"
        f"standard: {s['standard']}\n"
        f"version: {s['version']}\n"
        f"content: {s['content']}\n"
        f"type: {s['type']}\n"
        f"url: {s['url']}\n"
        f"-->\n\n"
        f"# {s['standard']} {s['version']} ({s['content']})\n\n"
        f"> Source: {s['url']}\n\n"
    )


def fetch_one(s: dict, force: bool) -> tuple[str, str]:
    """Returns (status, message)."""
    name = _name(s)
    out = MD_DIR / f"{name}.md"
    if out.exists() and not force:
        return "skip", f"{out.name} exists (use --force to refresh)"

    # Reuse a cached raw download if present (either extension), else fetch.
    cached = next((p for p in (RAW_DIR / f"{name}.pdf", RAW_DIR / f"{name}.html")
                   if p.exists()), None)
    try:
        if cached and not force:
            blob = cached.read_bytes()
            fmt = "pdf" if cached.suffix == ".pdf" else "html"
        else:
            blob, content_type = _download(s["url"])
            fmt = _detect_format(blob, content_type, s["type"])
            RAW_DIR.mkdir(parents=True, exist_ok=True)
            (RAW_DIR / f"{name}.{fmt}").write_bytes(blob)
    except Exception as exc:  # noqa: BLE001
        return "error", f"download failed: {exc}"

    try:
        body = _pdf_to_text(blob) if fmt == "pdf" else _html_to_md(blob, s["url"])
    except Exception as exc:  # noqa: BLE001
        return "error", f"convert failed ({fmt}): {exc}"

    body = (body or "").strip()
    if not body:
        return "error", f"no text extracted ({fmt}; dynamic page or scanned PDF?)"

    MD_DIR.mkdir(parents=True, exist_ok=True)
    out.write_text(_front_matter(s) + body + "\n", encoding="utf-8")

    note = f" [detected {fmt}, hint {s['type']}]" if fmt != s["type"] else ""
    msg = f"{out.name}  ({len(body):,} chars){note}"
    if len(body) < SHORT_TEXT_WARN:
        msg += "  ⚠ very short — check the source URL"
    return "ok", msg


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch + convert GS1 bucket-① sources")
    ap.add_argument("command", choices=["list", "fetch"])
    ap.add_argument("--only", nargs="*", help="restrict to these <std_ver_content> names")
    ap.add_argument("--force", action="store_true", help="re-download and re-convert")
    args = ap.parse_args()

    srcs = load_sources()
    if args.only:
        wanted = set(args.only)
        srcs = [s for s in srcs if _name(s) in wanted]
        if not srcs:
            print(f"no sources match --only {args.only}")
            sys.exit(1)

    if args.command == "list":
        for s in srcs:
            print(f"{_name(s):40s} {s['type']:4s}  {s['url']}")
        print(f"\n{len(srcs)} source(s) -> {MD_DIR}")
        return

    print(f"Fetching {len(srcs)} source(s) -> {MD_DIR}\n")
    counts = {"ok": 0, "skip": 0, "error": 0}
    for s in srcs:
        status, msg = fetch_one(s, args.force)
        counts[status] += 1
        icon = {"ok": "✓", "skip": "·", "error": "✗"}[status]
        print(f"  {icon} {_name(s):40s} {msg}")
    print(f"\nok={counts['ok']} skip={counts['skip']} error={counts['error']}")
    if counts["ok"]:
        print("Next: python gs1_rag.py ingest   (embed + store into ChromaDB)")


if __name__ == "__main__":
    main()
