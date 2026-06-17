"""GS1 MCP server — deterministic GS1 tools + the RAG knowledge entry point.

Run as a stdio MCP server (the chat backend launches it as a subprocess):

    python gs1_mcp_server.py

Tools
-----
Deterministic (compute, no LLM, bucket ②):
  validate_gtin, calculate_check_digit, parse_digital_link, build_digital_link,
  parse_element_string, epcis_object_event_template
Knowledge (RAG, bucket ①):
  search_gs1_knowledge   -> gs1_rag.search()

Resource:  gs1://ai-table   (common Application Identifiers)
Prompt:    explain_barcode  (templated explanation request)
"""
from __future__ import annotations

import json
from typing import Optional

from fastmcp import FastMCP

mcp = FastMCP("gs1")

# --------------------------------------------------------------------------- #
# Small reference tables
# --------------------------------------------------------------------------- #
# Common GS1 Application Identifiers: AI -> (title, fixed_length or None).
# Fixed-length AIs have no FNC1 terminator; variable ones do.
AI_TABLE: dict[str, dict] = {
    "00": {"title": "SSCC", "fixed": 18},
    "01": {"title": "GTIN", "fixed": 14},
    "02": {"title": "GTIN of contained trade items", "fixed": 14},
    "10": {"title": "Batch/Lot", "fixed": None},
    "11": {"title": "Production date (YYMMDD)", "fixed": 6},
    "13": {"title": "Packaging date (YYMMDD)", "fixed": 6},
    "15": {"title": "Best before date (YYMMDD)", "fixed": 6},
    "17": {"title": "Expiration date (YYMMDD)", "fixed": 6},
    "21": {"title": "Serial number", "fixed": None},
    "240": {"title": "Additional product identification", "fixed": None},
    "30": {"title": "Variable count", "fixed": None},
    "37": {"title": "Count of trade items", "fixed": None},
    "414": {"title": "GLN of physical location", "fixed": 13},
    "8003": {"title": "GRAI", "fixed": None},
    "8004": {"title": "GIAI", "fixed": None},
    "8006": {"title": "ITIP", "fixed": 18},
    "8010": {"title": "CPID", "fixed": None},
    "8017": {"title": "GSRN provider", "fixed": 18},
    "8018": {"title": "GSRN recipient", "fixed": 18},
    "253": {"title": "GDTI", "fixed": None},
    "255": {"title": "GCN", "fixed": None},
}

# GS1 Digital Link primary identifier path keys (AI -> short name used in URIs).
DL_PRIMARY = {"01": "gtin", "8006": "itip", "8013": "gmn", "8010": "cpid",
              "414": "gln", "417": "party", "8017": "gsrn", "8018": "gsrn",
              "255": "gcn", "00": "sscc", "253": "gdti", "401": "ginc",
              "402": "gsin", "8003": "grai", "8004": "giai"}


# --------------------------------------------------------------------------- #
# Check-digit helpers (GS1 modulo-10)
# --------------------------------------------------------------------------- #
def _mod10(payload: str) -> int:
    """GS1 mod-10 check digit over a digit string *excluding* the check digit.

    Weights alternate 3,1,3,1… starting (×3) from the rightmost payload digit.
    """
    total = 0
    for i, ch in enumerate(reversed(payload)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - (total % 10)) % 10


# --------------------------------------------------------------------------- #
# Deterministic tools (bucket ②)
# --------------------------------------------------------------------------- #
@mcp.tool
def calculate_check_digit(digits: str) -> dict:
    """Compute the GS1 modulo-10 check digit for a payload (without check digit).

    Works for GTIN-8/12/13/14, SSCC, GLN, etc. — pass all data digits except the
    final check digit. Returns the check digit and the completed string.
    """
    digits = digits.strip()
    if not digits.isdigit():
        return {"ok": False, "error": "input must contain only digits"}
    cd = _mod10(digits)
    return {"ok": True, "payload": digits, "check_digit": cd, "full": digits + str(cd)}


@mcp.tool
def validate_gtin(gtin: str) -> dict:
    """Validate a GTIN-8/12/13/14 (or SSCC-18) by recomputing its check digit."""
    g = gtin.strip()
    if not g.isdigit():
        return {"ok": False, "valid": False, "error": "input must contain only digits"}
    if len(g) not in (8, 12, 13, 14, 18):
        return {
            "ok": False,
            "valid": False,
            "error": f"unexpected length {len(g)} (expected 8/12/13/14, or 18 for SSCC)",
        }
    expected = _mod10(g[:-1])
    actual = int(g[-1])
    return {
        "ok": True,
        "valid": expected == actual,
        "length": len(g),
        "expected_check_digit": expected,
        "actual_check_digit": actual,
    }


@mcp.tool
def parse_element_string(element_string: str) -> dict:
    """Parse a bracketed GS1 element string into AI segments.

    Example: ``(01)09521234543213(17)251231(10)ABC123`` ->
    structured list of {ai, title, value}. Bracket notation only (the
    human-readable form); does not decode FNC1-delimited raw scans.
    """
    import re

    s = element_string.strip()
    if "(" not in s:
        return {"ok": False, "error": "expected bracket notation, e.g. (01)09521234543213"}
    segments = re.findall(r"\((\d{2,4})\)([^(]*)", s)
    if not segments:
        return {"ok": False, "error": "no (AI)value segments found"}
    parsed = []
    for ai, value in segments:
        info = AI_TABLE.get(ai, {})
        parsed.append(
            {
                "ai": ai,
                "title": info.get("title", "unknown AI"),
                "value": value,
                "known": ai in AI_TABLE,
            }
        )
    return {"ok": True, "segments": parsed}


@mcp.tool
def parse_digital_link(uri: str) -> dict:
    """Parse a GS1 Digital Link URI into primary key, qualifiers, and attributes.

    Example:
      https://id.gs1.org/01/09521234543213/10/ABC?17=251231
    -> primary {gtin: 09521234543213}, path qualifiers {10: ABC},
       data attributes {17: 251231}.
    """
    from urllib.parse import urlparse, parse_qsl

    parsed = urlparse(uri.strip())
    path_parts = [p for p in parsed.path.split("/") if p != ""]
    if len(path_parts) < 2 or len(path_parts) % 2 != 0:
        return {"ok": False, "error": "path must be /AI/value pairs (even count)"}

    pairs = list(zip(path_parts[0::2], path_parts[1::2]))
    primary_ai, primary_val = pairs[0]
    if primary_ai not in DL_PRIMARY:
        return {"ok": False, "error": f"'{primary_ai}' is not a valid DL primary identifier AI"}

    result = {
        "ok": True,
        "scheme_authority": f"{parsed.scheme}://{parsed.netloc}",
        "primary": {"ai": primary_ai, "key": DL_PRIMARY[primary_ai], "value": primary_val},
        "qualifiers": [
            {"ai": ai, "title": AI_TABLE.get(ai, {}).get("title", "unknown"), "value": v}
            for ai, v in pairs[1:]
        ],
        "attributes": [
            {"ai": ai, "title": AI_TABLE.get(ai, {}).get("title", "unknown"), "value": v}
            for ai, v in parse_qsl(parsed.query)
        ],
    }
    if primary_ai == "01":
        result["gtin_valid"] = (len(primary_val) == 14 and primary_val.isdigit()
                                and _mod10(primary_val[:-1]) == int(primary_val[-1]))
    return result


@mcp.tool
def build_digital_link(
    primary_ai: str,
    primary_value: str,
    domain: str = "https://id.gs1.org",
    qualifiers: Optional[dict] = None,
    attributes: Optional[dict] = None,
) -> dict:
    """Build a GS1 Digital Link URI from a primary key plus optional qualifiers
    (path) and data attributes (query string).

    qualifiers / attributes are {AI: value} dicts, e.g. qualifiers={"10": "LOT"},
    attributes={"17": "251231"}.
    """
    if primary_ai not in DL_PRIMARY:
        return {"ok": False, "error": f"'{primary_ai}' is not a valid DL primary identifier AI"}
    from urllib.parse import urlencode

    path = f"/{primary_ai}/{primary_value}"
    for ai, val in (qualifiers or {}).items():
        path += f"/{ai}/{val}"
    uri = domain.rstrip("/") + path
    if attributes:
        uri += "?" + urlencode(attributes)
    return {"ok": True, "uri": uri}


@mcp.tool
def epcis_object_event_template(
    biz_step: str = "shipping",
    disposition: str = "in_transit",
    action: str = "OBSERVE",
    epc_list: Optional[list[str]] = None,
) -> dict:
    """Return a minimal, schema-valid EPCIS 2.0 ObjectEvent (JSON-LD) skeleton.

    Fill in eventTime/timeZoneOffset/readPoint for real use. CBV vocabulary is
    referenced via the urn:epcglobal:cbv:* URNs.
    """
    event = {
        "@context": ["https://ref.gs1.org/standards/epcis/2.0.0/epcis-context.jsonld"],
        "type": "EPCISDocument",
        "schemaVersion": "2.0",
        "creationDate": "REPLACE_WITH_ISO8601",
        "epcisBody": {
            "eventList": [
                {
                    "type": "ObjectEvent",
                    "eventTime": "REPLACE_WITH_ISO8601",
                    "eventTimeZoneOffset": "+09:00",
                    "action": action,
                    "bizStep": f"urn:epcglobal:cbv:bizstep:{biz_step}",
                    "disposition": f"urn:epcglobal:cbv:disp:{disposition}",
                    "epcList": epc_list or ["urn:epc:id:sgtin:0614141.107346.2017"],
                    "readPoint": {"id": "urn:epc:id:sgln:0614141.07346.1234"},
                }
            ]
        },
    }
    return {"ok": True, "event": event, "note": "Replace REPLACE_WITH_ISO8601 placeholders."}


# --------------------------------------------------------------------------- #
# Knowledge tool (bucket ①) — the RAG entry point
# --------------------------------------------------------------------------- #
@mcp.tool
def search_gs1_knowledge(
    query: str,
    k: int = 5,
    standard: Optional[str] = None,
    version: Optional[str] = None,
) -> dict:
    """Search the GS1 knowledge base (ingested standards, guidelines, articles).

    Use this for conceptual/explanatory questions about GS1 standards — EPCIS,
    CBV, Digital Link, the Resolver standard, TDS/TDT, Digital License, the GS1
    General Specifications, etc. Returns the most relevant passages with their
    source, standard and version so answers can be cited and version-attributed.

    Optional filters: ``standard`` (e.g. "epcis") and ``version`` (e.g. "2.0")
    restrict retrieval to a specific standard/edition — use them when the user
    pins a version, to avoid mixing editions.
    """
    try:
        import gs1_rag
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"RAG module unavailable: {exc}"}

    where = None
    if standard and version:
        where = {"$and": [{"standard": standard}, {"version": version}]}
    elif standard:
        where = {"standard": standard}
    elif version:
        where = {"version": version}

    try:
        hits = gs1_rag.search(query, k=k, where=where)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"search failed: {exc}. Has the knowledge base been built? "
            "Run: python gs1_ingest.py fetch && python gs1_rag.py ingest",
        }

    if not hits:
        return {"ok": True, "results": [], "note": "no matching passages (empty index or no hit)"}

    results = []
    for h in hits:
        m = h["metadata"]
        results.append(
            {
                "text": h["text"],
                "source": m.get("source"),
                "standard": m.get("standard"),
                "version": m.get("version"),
                "heading": m.get("heading"),
                "distance": round(h["distance"], 4),
            }
        )
    return {"ok": True, "results": results}


# --------------------------------------------------------------------------- #
# Resource + prompt
# --------------------------------------------------------------------------- #
@mcp.resource("gs1://ai-table")
def ai_table() -> str:
    """Common GS1 Application Identifiers (AI -> title, fixed length)."""
    return json.dumps(AI_TABLE, ensure_ascii=False, indent=2)


@mcp.prompt
def explain_barcode(data: str) -> str:
    """Prompt template: ask the assistant to fully decode a barcode payload."""
    return (
        f"次のGS1バーコードのデータを解説してください: {data}\n\n"
        "各Application Identifier (AI) の意味、値、チェックデジットの妥当性、"
        "想定される用途を日本語で説明し、必要なら parse_element_string / "
        "parse_digital_link / validate_gtin ツールで検証してください。"
    )


def main() -> None:
    """Run the server. An external MCP client (a separate chat app) connects via:

    - stdio (default): the client launches this file as a subprocess.
        python gs1_mcp_server.py
    - HTTP: the client connects over the network (use auth + TLS if exposed).
        python gs1_mcp_server.py --http               # 127.0.0.1:8000/mcp
        GS1_MCP_TRANSPORT=http GS1_MCP_PORT=9000 python gs1_mcp_server.py
    """
    import argparse
    import os

    ap = argparse.ArgumentParser(description="GS1 MCP server (RAG + deterministic tools)")
    ap.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    ap.add_argument("--host", default=os.environ.get("GS1_MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("GS1_MCP_PORT", "8000")))
    args = ap.parse_args()

    transport = "http" if (args.http or os.environ.get("GS1_MCP_TRANSPORT") == "http") else "stdio"
    if transport == "http":
        mcp.run(transport="http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
