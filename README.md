# GS1 Q&A アシスタント

GS1標準（EPCIS / CBV / GS1 Digital Link / Resolver / TDS・TDT / GS1 Digital
License / 一般仕様 など）について日本語でなんでも聞けるQ&Aアシスタント。
自己ホスト・低コスト。回答は出典（標準名・版）付き。

## アーキテクチャ

```
ブラウザ(index.html) ──HTTP──▶ gs1_chat_app.py ──Claude API──▶ Anthropic
                                  │  (MCPクライアント)
                                  └─stdio─▶ gs1_mcp_server.py
                                              ├─ 決定論ツール6種（計算）
                                              └─ search_gs1_knowledge ─▶ gs1_rag.py ─▶ ChromaDB
```

- **RAG＝中身（知識）**、**MCP＝挿し口（接続規格）**、**MCPサーバー＝器**。
  RAGはMCPサーバー内の1ツール `search_gs1_knowledge` として公開。
- バックエンド自身がMCPクライアントになり、MCPサーバーはstdioでローカル起動。
  Anthropicにはツール定義と実行結果のみ渡る（完全自己ホスト）。

## ファイル

| ファイル | 役割 |
|---|---|
| `gs1_rag.py` | RAGコア：chunk_text / embed / ingest / search（ChromaDB） |
| `gs1_ingest.py` | 取り込み：URL取得→HTML本文抽出/PDF抽出→版付きMarkdown生成 |
| `gs1_mcp_server.py` | MCPサーバー：決定論ツール6種＋`search_gs1_knowledge`＋リソース/プロンプト |
| `gs1_chat_app.py` | チャットBE：FastAPI＋AsyncAnthropic＋FastMCP Client、エージェントループ |
| `index.html` | 最小チャットUI |
| `sources.yaml` | RAGに入れる①バケットのソース定義（版・種別付き） |

## セットアップ

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
```

## 知識ベースの構築（①バケットのみ）

```bash
python gs1_ingest.py list                 # 取得対象の確認
python gs1_ingest.py fetch                # 取得→data/md/ に版付きMarkdown
python gs1_rag.py ingest                  # 埋め込み→ChromaDBへ格納（初回はモデルDL）
python gs1_rag.py search "EPCIS ObjectEventとは"   # ★検索の検証（版・チャンクを確認）
```

ファイル名規約 `standard_version_content.md`（例 `epcis_2.0_spec.md`）から
standard / version をメタデータ化。検索は `standard` / `version` で絞り込み可能
（版の取り違え防止）。

> ⚠ `ref.gs1.org/standards/*` の一部は**ランディングページ**で、本文が薄いことが
> あります。取り込み時に文字数が少ないと警告（`⚠ very short`）を出すので、
> `sources.yaml` のURLを実ドキュメントに差し替えて再取得してください。

## 起動

```bash
uvicorn gs1_chat_app:app --reload --port 8000
# http://localhost:8000/
```

## バケットの仕分け

- **① RAG向き**（`sources.yaml`に定義、取り込んで検索）：各標準・ガイドライン・解説記事・PDF。
- **② ツール向き**（RAGに入れず計算）：Syntax Engine / チェックデジット / 2Dサイズ /
  TDS・TDT Encoder / User Memory enc-dec / TID Decoder / Resolver Test Suite。
  → 一部は `gs1_mcp_server.py` の決定論ツールとして実装済み。
- **③ データ向き**（構造化）：`gs1Voc.jsonld`、linktypes。GitHubリポはREADME/docsのみ。

## 環境変数

| 変数 | 既定 | 用途 |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | 必須 |
| `GS1_MODEL` | `claude-sonnet-4-6` | チャットモデル |
| `GS1_EMBED_MODEL` | `intfloat/multilingual-e5-base` | 埋め込み（`BAAI/bge-m3`でコード検索強化） |
| `GS1_RAG_DATA` | `./data` | ベクトルストア＋Markdownの置き場 |
| `GS1_CHUNK_MAX` / `GS1_CHUNK_OVERLAP` | `1200` / `150` | チャンク分割 |

## 既知の注意点

- 本番は常駐プロセス＋永続ディスク必須（埋め込みモデル＋ベクトルストアは状態あり）。
  純サーバーレス/エッジ不可。HTTP公開時は前段に認証＋TLS。
- コード（例 AI 8003）の完全一致はベクトル検索が苦手 → `bge-m3` か BM25併用を将来検討。
