# RAG（/chat）の動作確認（Phase 4）

chiken-api の `POST /chat` は、研究室の知識ベースを根拠にした**出典付き回答**を返す。
実装は `app/api/chiken_api/rag.py`、APIの形はdesign書10章の「Phase 4 chatリクエスト/レスポンス例」を参照。

## 処理の流れ

0. 会話の続き（リクエストに `history` がある）なら、直近 `RAG_HISTORY_MESSAGES` 件の会話と質問から、
   LLMで単独で意味が通る検索クエリを作る（「その手順は？」→「PCRの手順」, Issue #87）。以降の検索・Rerankはこのクエリで行う
1. 質問（または書き換えた検索クエリ）をEmbeddingする
2. ハイブリッド検索の候補を集める（Dense・Keywordの上位 `API_HYBRID_CANDIDATES` 件ずつ → RRF。
   [search-api-setup.md](search-api-setup.md) 4節）
3. Reranker（[reranker-setup.md](reranker-setup.md)）で関連度順に並べ替える
4. 関連度が `RAG_MIN_RERANK_SCORE`（既定0.3）以上の上位 `RAG_TOP_K`（既定5）件を根拠として選ぶ
5. **根拠が1件もなければ、LLMを呼ばずに回答を控える**（`abstained: true`）
   LLMの入力上限に収まらない場合は、ここで会話や根拠を削る（次節）
6. 根拠に `[S1]`〜`[Sk]` を付けてLLMに渡す。system promptはdesign書5.2節の3原則
   （根拠にない内容を断定しない / 分からなければ「資料からは分かりません。」と答える / 各文にSource IDを付ける）
   会話の続きなら、根拠の前に過去の質問と回答（`[Sn]` は今回の番号と食い違うため除く）も渡す
7. 回答中の `[Sn]` を拾い、各根拠に `cited` を付けて返す。`[S1, S2]` や `[S1、S2]` とまとめて書かれたものも拾う
8. 回答が長さの上限（`LLM_MAX_TOKENS` など）に達して途中で切れた場合は、`truncated: true` を付けて返す

LLM（Qwen3）の思考モードは無効にして呼び出す（[llm-setup.md](llm-setup.md) の既知の制約への対応）。

## LLMの入力上限（Issue #124）

LLMに渡す全体（システムの指示・根拠・会話・質問）と回答用の `LLM_MAX_TOKENS` の合計を、
`LLM_CONTEXT_SIZE`（`compose.yaml` の `llm` の `--ctx-size` と同じ値）に収める。誤差に備えて64トークンを空ける。

収まらないときは、収まるまで次の順に削る。収まる場合は何も変えない。

1. 古い会話から、質問と回答の1往復ずつ
2. 会話をすべて削っても収まらなければ、関連度の低い根拠から1件ずつ（最低1件は残す）。
   レスポンスの `sources` にも、実際に渡した根拠だけを入れる
3. それでも収まらなければ、LLMを呼ばずに413を返す

検索クエリの書き換えでも、同じように古い会話から削る。会話を1つも渡せなければ、書き換えずに元の質問で検索する。

この上限は質問1件ごとのもの。同時に使ったときに合計が `--ctx-size` を超えないよう、`llm` は `--parallel 1` で
1件ずつ処理する。後から来た質問は順番を待つ。理由、待ち時間の目安、件数の増やし方は
[llm-setup.md](llm-setup.md) の「同時に処理する件数」を参照。

### トークン数の数え方

| 方法 | 良い点 | 問題点 |
| --- | --- | --- |
| llama.cppの `/tokenize`（採用） | 使用中のモデルで正確に数えられる | LLMへの通信が増える |
| 文字数からの見積もり | 通信が要らない | 1文字あたりのトークン数は文章で変わる。確実に安全な値（1バイト=1トークン）では、日本語の根拠や会話を必要以上に削る |

- バイト数が上限以下なら必ず収まるため、`/tokenize` を呼ばない。短い会話や根拠では待ち時間が増えない
- 呼び出しは、書き換えと回答でそれぞれ1回と、削るたびに1回。文章を分割するだけで生成はしないため短時間の見込み（実機では未確認）
- `/tokenize` が2秒以内に成功しなければ、1文字を1トークンと見積もって続ける。その後30秒間は `/tokenize` を呼ばない。
  この見積もりは、絵文字や珍しい漢字が多いと実際より少なくなることがある

## 障害時の挙動

| 状況 | `/chat` | `/search` |
| --- | --- | --- |
| Embedding停止 | 502 | 502 |
| Reranker停止 | 503 | semantic: 正常 / hybrid: RRF順で返す |
| LLM停止 | 503（根拠なしで回答を控える場合は200） | 正常 |
| 順番待ちを含むLLMの呼び出し1回が `LLM_TIMEOUT_SECONDS` を超える | その質問だけ503 | 正常 |
| `/tokenize` だけ失敗 | 文字数の見積もりで続ける | 正常 |
| 質問と根拠1件でも入力上限を超える | 413 | 正常 |

`api` サービスの `depends_on` に `llm` / `reranker` は入れていない。AI系が止まっていても、
検索（Phase 3の価値）は使い続けられる。

## 設定（config/docker.env）

| 変数 | 既定値 | 意味 |
| --- | --- | --- |
| `RAG_TOP_K` | 5 | LLMに渡す根拠の最大件数（リクエストの `top_k` で1〜10の範囲で上書き可） |
| `RAG_MIN_RERANK_SCORE` | 0.3 | 根拠として採用するRerank関連度の下限 |
| `RAG_HISTORY_MESSAGES` | 6 | 文脈としてLLMに渡す直近の発言数（1往復2件）。0で履歴を使わない |
| `LLM_MAX_TOKENS` | 1024 | 回答の最大生成トークン数 |
| `LLM_CONTEXT_SIZE` | 8192 | LLMの入力と回答を合わせた上限。`llm` の `--ctx-size` と同じ値にする（`--parallel` を増やす場合は [llm-setup.md](llm-setup.md) の「同時に処理する件数」を参照。`compose.cpu.yaml` では4096に上書き済み） |
| `LLM_TIMEOUT_SECONDS` | 120 | LLMの呼び出し1回ごとの応答待ちのタイムアウト。順番待ちの時間も含む |
| `API_HYBRID_CANDIDATES` | 20 | Dense・Keywordそれぞれから取る候補チャンク数（Rerankerには最大でこの2倍を渡す） |

ログには、渡した会話の件数と上限のため除いた件数・根拠の件数・引用された件数・回答を控えたかどうか・途中で切れたかどうか・各段階の処理時間を出す。
質問本文（書き換えた検索クエリを含む）はログに出さない。

## 動作確認

```bash
cd app
docker compose run --rm --no-deps --entrypoint sh outline -c \
  "wget -qO- --header='Content-Type: application/json' \
   --post-data='{\"question\":\"PCRのアニーリング温度は？\"}' http://api:8000/chat"
```

ブラウザからは、Reverse Proxy経由で `https://portal.lab.local/search/api/chat` に届く。

## GPU機での確認（未実施）

開発機（GPUなし、RAM 7.7GB）では、モデルのコンテナを動かさずにユニットテスト（外部サービスはモック）だけで
開発した（[cpu-dev-setup.md](cpu-dev-setup.md)）。GPU機で次を確認する。

- [ ] `embedding` / `reranker` / `llm` / `api` がすべて `healthy`
- [ ] 知識ベースにある内容を質問すると、`[Sn]` 付きの回答が返り、`sources` の `url` から元のOutlineページを開ける
- [ ] 知識ベースにない内容（例: 「明日の天気は？」）を質問すると、`abstained: true` になる
- [ ] `timings` の各値（目安: 合計10秒以内）
- [ ] `RAG_MIN_RERANK_SCORE` の妥当性（代表的な質問で、関連する文書の関連度と無関係な文書の関連度を見比べて調整する）
- [ ] 「PCRとは？」→「その手順は？」のように続けて質問すると、前の話題を踏まえた根拠と回答が返る（`timings.rewrite_ms` の目安: 数秒以内）
- [ ] `docker compose logs llm` で、`n_slots` が1、1件が使える長さ（`n_ctx_slot`）が `LLM_CONTEXT_SIZE` 以上になっている
- [ ] 長い回答が返る質問を4往復以上続けても、AI回答がエラーにならない。`docker compose logs api` に
      「文字数で見積もります」の警告が出ない（会話を削った場合は「長さの上限でN件を除外」のNが1以上になる）
- [ ] 長い会話を3件同時に送っても、全件が200で順に返る（`--parallel 1` を付ける前は、本番で全件が503になった）
- [ ] ふだんの長さの質問を3〜5件同時に送ったときの、いちばん遅い人の待ち時間と、1024トークン近い長い回答1件の時間
- [ ] `docker compose stop llm reranker` の状態で、`/search` が動き、`/chat` が503を返す
