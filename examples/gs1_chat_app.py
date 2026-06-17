"""GS1 Q&A chat backend — FastAPI + AsyncAnthropic + FastMCP client.

The backend is itself an MCP *client*: it launches ``gs1_mcp_server.py`` over
stdio, advertises its tools to Claude, and runs an agent loop so Claude can call
the deterministic GS1 tools and ``search_gs1_knowledge`` (RAG) before answering.
Anthropic only ever sees tool *definitions* and tool *results* — the knowledge
base and models stay fully self-hosted.

Run (from the repo root):
    pip install -r examples/requirements.txt
    export ANTHROPIC_API_KEY=...
    uvicorn examples.gs1_chat_app:app --reload --port 8000
    # open http://localhost:8000/
"""
from __future__ import annotations

import os
from pathlib import Path

from anthropic import AsyncAnthropic
from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel

from fastmcp import Client

MODEL = os.environ.get("GS1_MODEL", "claude-sonnet-4-6")
MAX_TOKENS = int(os.environ.get("GS1_MAX_TOKENS", "2048"))
MAX_AGENT_TURNS = int(os.environ.get("GS1_MAX_TURNS", "8"))
HERE = Path(__file__).resolve().parent

SYSTEM_PROMPT = (
    "あなたはGS1標準（EPCIS / CBV / GS1 Digital Link / Resolver / TDS・TDT / "
    "GS1 Digital License / GS1 General Specifications など）の専門アシスタントです。\n"
    "- 回答は日本語で、簡潔かつ正確に。\n"
    "- 概念・仕様・実装方針の質問には必ず search_gs1_knowledge で知識ベースを検索し、"
    "得られた一節に基づいて答え、出典（標準名・版・見出し）を明記してください。\n"
    "- 版が関わる場合は版を取り違えないよう、standard / version フィルタを使ってください。\n"
    "- GTIN検証・チェックデジット・Digital Linkの解析/生成・要素ストリング解析・"
    "EPCISイベント雛形は、推測せず該当ツールで計算してください。\n"
    "- 知識ベースに根拠が無い場合は、その旨を述べ推測だと明示してください。"
)

app = FastAPI(title="GS1 Q&A Assistant")
anthropic = AsyncAnthropic()  # reads ANTHROPIC_API_KEY
# Reference client only — the real chat app is a SEPARATE project. The MCP
# server lives one directory up (this file is under examples/). Launched here
# over stdio; to connect over HTTP instead, point a fastmcp HTTP client at the
# URL from `python gs1_mcp_server.py --http`.
MCP_SERVER = HERE.parent / "gs1_mcp_server.py"
mcp_client = Client(str(MCP_SERVER))


class ChatRequest(BaseModel):
    message: str


def _to_anthropic_tools(mcp_tools) -> list[dict]:
    """FastMCP tool objects -> Anthropic tool schema."""
    out = []
    for t in mcp_tools:
        out.append(
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.inputSchema,
            }
        )
    return out


def _tool_result_text(result) -> str:
    """Flatten an MCP tool result into text for the model."""
    # FastMCP returns a result whose .content is a list of content blocks.
    parts = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    if not parts and getattr(result, "data", None) is not None:
        import json

        parts.append(json.dumps(result.data, ensure_ascii=False))
    return "\n".join(parts) if parts else "(no content)"


async def run_agent(user_message: str) -> str:
    """Agentic loop: let Claude call MCP tools until it produces a final answer."""
    async with mcp_client:
        tools = _to_anthropic_tools(await mcp_client.list_tools())
        messages = [{"role": "user", "content": user_message}]

        for _ in range(MAX_AGENT_TURNS):
            resp = await anthropic.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=tools,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason != "tool_use":
                return "".join(b.text for b in resp.content if b.type == "text").strip()

            # Execute every requested tool call, collect results.
            tool_results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                try:
                    result = await mcp_client.call_tool(block.name, block.input or {})
                    content = _tool_result_text(result)
                except Exception as exc:  # noqa: BLE001
                    content = f"tool error: {exc}"
                tool_results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": content}
                )
            messages.append({"role": "user", "content": tool_results})

        return "（ツール呼び出しが上限に達しました。質問を分割して再度お試しください。）"


@app.post("/chat")
async def chat(req: ChatRequest):
    answer = await run_agent(req.message)
    return {"answer": answer}


@app.get("/")
async def index():
    return FileResponse(str(HERE / "index.html"))


@app.get("/health")
async def health():
    return {"status": "ok", "model": MODEL}
