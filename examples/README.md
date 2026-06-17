# examples/ — reference chat client (NOT part of the core project)

The core project is **RAG construction + MCP server** only. The chat app is
implemented separately. These files are kept as a minimal reference for how an
external app can consume the MCP server.

- `gs1_chat_app.py` — FastAPI backend that acts as an MCP **client**: it launches
  `../gs1_mcp_server.py` over stdio, exposes its tools to Claude, and runs an
  agent loop. Shows the tool-schema conversion and tool-result handling.
- `index.html` — minimal chat UI.

Run (from the repo root, with the core deps already installed):

```bash
pip install -r examples/requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
uvicorn examples.gs1_chat_app:app --port 8000
# http://localhost:8000/
```

To connect over HTTP instead of stdio, start the server with
`python gs1_mcp_server.py --http` and point a fastmcp HTTP client at the URL.
