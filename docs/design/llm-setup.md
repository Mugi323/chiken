# LLM基盤（llama.cpp）の動作確認（Issue #48）

`app/compose.yaml` に追加した `llm` サービス。llama.cppでQwen3-8B（GGUF, Q4_K_M量子化）を
OpenAI互換APIとして配信する。開発機・本番サーバともにNVIDIA GPU搭載であることを確認済みのため、
CUDA版イメージ・フルGPUオフロード構成を採用している。

## 前提

- `./app/scripts/start.sh` で `llm` サービスが起動していること。
- ホストにNVIDIA GPU・ドライバ・`nvidia-container-toolkit`が導入済みで、
  `docker info` の `Runtimes` に `nvidia` が含まれていること。

## 1. 起動確認

```bash
docker compose ps llm
docker compose logs llm
```

初回起動時はモデル（約4.7GB）のダウンロードが発生し、`healthy` になるまで数分かかる
（実機で確認: 回線速度依存。ヘルスチェックの `start_period` はこれを考慮した値にしてある）。

## 2. 動作確認（OpenAI互換API）

APIキーは `config/docker.env` の `LLAMA_API_KEY`（`setup.sh` が自動生成）。

```bash
docker compose run --rm --no-deps --entrypoint sh api -c \
  "wget -qO- --header='Authorization: Bearer <LLAMA_API_KEYの値>' \
   --header='Content-Type: application/json' \
   --post-data='{\"messages\":[{\"role\":\"user\",\"content\":\"こんにちは\"}],\"max_tokens\":200}' \
   http://llm:80/v1/chat/completions"
```

日本語で応答が返ることを確認する。

## 3. VRAM使用量

実機（RTX 3060, 12GB VRAM）で `embedding` サービスと同時稼働させ、`nvidia-smi` で
合計使用量が12GB以内に収まることを確認済み（実測: 約8GB）。Reranker（別Issue）を
追加する際は、追加分のVRAM使用量にも注意すること。

```bash
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

## 4. メモリの上限（`--cache-ram`、Issue #150）

llama.cppは、過去の入力の計算結果をメモリにため、同じ書き出しの入力が来たときに再利用する。
指定しないと上限は8192MiBで、使うほど増える。ほかのサービスに影響しないよう、`--cache-ram 0` でためないようにする。

- 理由: 手元の比較では、ためても応答は速くならず、回答も同じだった
- 欠点: 長い会話を複数人が交互に続けると、前の会話を計算し直すため、応答が遅くなる可能性がある。
  目立って遅くなったら、`--cache-ram 2048`（2GiBまで。約14,500トークン分）などの上限付きの値を検討する
- `0` でも、GPUメモリに残っている直前の入力は再利用される。モデルの実行に使うメモリは減らない
- コンテナのメモリ上限（`mem_limit`）は本番には付けない。達すると強制終了され、AI回答が止まるため

手元での比較（2027-01-01。Windows版の同じ版b11277、Qwen3-4B、3人が交互に3往復する想定の15回、各1回の測定）:

| 指定 | メモリの増加 | 合計時間 | 回答 |
|---|---|---|---|
| なし（8192） | 約1.4GiB（増加の途中） | 95.8秒 | — |
| `2048` | 約1.4GiB（上限に届く前） | 92.5秒 | すべて同じ |
| `512` | 約0.5GiB（上限に達し、古いものから消えた） | 90.8秒 | すべて同じ |
| `0` | ほぼ増えない | 87.2秒 | すべて同じ |

本番（Qwen3-8B、CUDA版）での効果と応答時間は未確認。

## 既知の制約・注意点

- Qwen3-8Bは既定で拡張思考（reasoning）モードを使う。レスポンスの `content` が空で
  `reasoning_content` にのみ内容が入り、`max_tokens` を使い切って `finish_reason: "length"`
  になることがある（実機で確認）。RAGエンドポイント（Phase 4、別Issue）実装時は、
  thinkingモードの無効化またはmax_tokensを十分大きく取る対応が必要。
- GPU未搭載環境ではこのサービスは動作しない。design書4.5節の通りPhase 1〜3ではLLMは
  必須ではないため、GPU非搭載サーバでは `llm` サービスを起動しない運用も可能
  （`start.sh` で起動した後に `docker compose stop llm` で止める）。
- モデル選定は固定ではない（design書4.5節）。`--hf-repo` / `--hf-file` を変更すれば
  別モデルに切り替えられる。

## 同時に処理する件数（Issue #124）

`--parallel 1` を付け、LLMの呼び出しを1件ずつ順番に処理する。

**理由**: llama.cpp（b11277）の既定では、4件まで同時に処理し、`--ctx-size`（8192トークン）を全件で分け合う。
受け付けるときに調べるのは1件ごとの長さだけなので、合計が8192を超えると、空くのを待たずに処理中の全件が失敗する。
本番でも、長い会話を3件同時に送ると全件が503になった。chiken-apiの入力上限（[rag-setup.md](rag-setup.md)）は
1件ごとの長さを収めるもので、合計の超過は防げない。

### 待ち時間の目安

後から来た質問は、前の質問が終わるまで待つ。短い質問でも、先に長い質問があれば待つ。
待ち時間は `LLM_TIMEOUT_SECONDS`（既定120秒）に含まれ、超えるとその質問だけが503になる。

1回の呼び出しがT秒なら、待てるのは自分を含めて約 120÷T 人。次の表は計算した目安で、本番で人数を試した結果ではない。

| 1回の時間 | 人数の目安 |
| --- | --- |
| 5秒 | 約24人 |
| 10秒 | 約12人 |
| 20秒 | 約6人 |

- 本番で長い会話を1件だけ送ったときは、`/chat` 全体で4〜5秒だった。上限の1024トークンまで回答したときの時間は未測定
- 会話の続きでは、検索クエリの書き換えと回答で2回呼び、それぞれ順番を待つ。そのため全体では120秒を超えることもある

### 件数を増やすとき

`--ctx-size` も一緒に増やし、`LLM_CONTEXT_SIZE` × `--parallel` の値にする（2件なら16384）。
`LLM_CONTEXT_SIZE` は1件あたりの上限なので、8192のまま変えない。

- `--parallel` だけを増やすと、1件が使える長さが減り（2件なら4096）、長い会話が1件でも失敗する見込み（ソースコードから判断。未測定）
- `--ctx-size` を8192増やすと、GPUメモリが約1,152MiB増える見込み（モデルの情報からの計算。本番では未確認）
- 小さいモデル（0.6B）を使った開発機の測定では、2件同時にしても、最後の人の待ち時間はほぼ変わらなかった。本番のモデルでは未確認

設定は、ログの `n_slots = 1` と `n_ctx_slot = 8192` で確かめる（CPU構成では4096）。

```bash
docker compose logs llm | grep n_slots
```
