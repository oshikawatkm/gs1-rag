# GS1 RAG + MCP サーバー

GS1標準（EPCIS / CBV / GS1 Digital Link / Resolver / TDS・TDT / GS1 Digital
License / 一般仕様 など）の知識を **RAG** で検索し、**MCPサーバー**として公開する
プロジェクト。出典（標準名・版）付きで返す。自己ホスト・低コスト。

> **スコープ**: このリポジトリは **RAG構築＋MCPサーバー** のみ。チャットアプリ
> （Q&A UI）は **別アプリ** として実装する。参考用の最小クライアントは
> [`examples/`](examples/) に置いてある（メンテ対象外）。

## アーキテクチャ

```
別アプリ（外部MCPクライアント）
   │  stdio（サブプロセス起動）  または  HTTP（ネットワーク接続）
   ▼
gs1_mcp_server.py  ── MCPサーバー
   ├─ 決定論ツール6種（GTIN検証 / チェックデジット / Digital Link 解析・生成 /
   │                    element string 解析 / EPCIS ObjectEvent テンプレート）
   └─ search_gs1_knowledge ─▶ gs1_rag.py ─▶ ChromaDB（永続）
```

- **RAG＝中身（知識）**、**MCP＝挿し口（接続規格）**、**MCPサーバー＝器**。
  RAGはMCPサーバー内の1ツール `search_gs1_knowledge` として公開。
- Anthropic等のLLMには、別アプリ側からツール定義と実行結果のみ渡る（完全自己ホスト）。

## ファイル

| ファイル | 役割 |
|---|---|
| `gs1_rag.py` | RAGコア：chunk_text / embed / ingest / search（ChromaDB） |
| `gs1_ingest.py` | 取り込み：URL取得→HTML本文抽出/PDF抽出→版付きMarkdown生成 |
| `gs1_mcp_server.py` | MCPサーバー：決定論ツール6種＋`search_gs1_knowledge`＋リソース/プロンプト |
| `sources.yaml` | RAGに入れる①バケットのソース定義（版・種別付き） |
| `examples/` | 参考：別アプリ実装の見本（チャットBE＋UI）。メンテ対象外 |

## セットアップ

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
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

## MCPサーバーの起動（別アプリから接続）

```bash
# stdio（既定）— 別アプリがこのファイルをサブプロセスとして起動する場合
python gs1_mcp_server.py

# HTTP — 別アプリがネットワーク経由で接続する場合（既定 127.0.0.1:8000/mcp）
python gs1_mcp_server.py --http
GS1_MCP_TRANSPORT=http GS1_MCP_PORT=9000 python gs1_mcp_server.py
```

別アプリ側（MCPクライアント）の最小例は [`examples/`](examples/) を参照。
HTTP公開時は前段に**認証＋TLS**を置くこと。

## バケットの仕分け

- **① RAG向き**（`sources.yaml`に定義、取り込んで検索）：各標準・ガイドライン・解説記事・PDF。
- **② ツール向き**（RAGに入れず計算）：Syntax Engine / チェックデジット / 2Dサイズ /
  TDS・TDT Encoder / User Memory enc-dec / TID Decoder / Resolver Test Suite。
  → 一部は `gs1_mcp_server.py` の決定論ツールとして実装済み。
- **③ データ向き**（構造化）：`gs1Voc.jsonld`、linktypes。GitHubリポはREADME/docsのみ。

## 環境変数

| 変数 | 既定 | 用途 |
|---|---|---|
| `GS1_EMBED_MODEL` | `BAAI/bge-m3` | 埋め込み（検証で6/8。`intfloat/multilingual-e5-base`は軽量だが3/8） |
| `GS1_RAG_DATA` | `./data` | ベクトルストア＋Markdownの置き場 |
| `GS1_RAG_COLLECTION` | `gs1` | ChromaDBコレクション名 |
| `GS1_CHUNK_MAX` / `GS1_CHUNK_OVERLAP` | `1200` / `150` | チャンク分割 |
| `GS1_MCP_TRANSPORT` | `stdio` | `http` でHTTPサーバー化 |
| `GS1_MCP_HOST` / `GS1_MCP_PORT` | `127.0.0.1` / `8000` | HTTP時のバインド先 |

## 既知の注意点

- 本番は常駐プロセス＋永続ディスク必須（埋め込みモデル＋ベクトルストアは状態あり）。
  純サーバーレス/エッジ不可。HTTP公開時は前段に認証＋TLS。
- 日本語クエリ × 英語仕様書の混在では言語バイアスで取り違えが出やすい。既定の
  `BAAI/bge-m3` で大幅改善（Step 7検証 6/8、e5-baseは3/8）。残る取り違えは
  `search_gs1_knowledge` の `standard`/`version` フィルタで確実に回避できる。
- コード（例 AI 8003）の完全一致はベクトル検索が苦手。さらに精度が要るなら
  BM25併用のハイブリッド検索（RRF融合）を将来追加。
