# Reranker基盤（llama.cpp + Qwen3-Reranker-0.6B）の動作確認（Issue #50）

`app/compose.yaml` に追加した `reranker` サービス。検索候補を、クエリとの関連度で並べ替える
cross-encoder。Phase 4のハイブリッド検索/RAGで、LLMに渡す根拠を選ぶときに使う。

## 構成

- イメージ: llama.cppのCUDA版（`--reranking` モード）。版は [ai-image-versions.md](ai-image-versions.md) を参照
- モデル: `ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF`（ggml-org公式のGGUF変換版。元モデルはApache-2.0）
- エンドポイント: `POST http://reranker:80/v1/rerank`（Docker内部ネットワークのみ。APIキーなし）

### TEIを使わなかった理由

Issueの当初案はTEI（Embeddingと同じ仕組み）だった。しかしTEI 1.9では、次の2つとも起動できなかった（実機で確認）。

- `Qwen/Qwen3-Reranker-0.6B`: CausalLM型のため、pooling設定が見つからずエラーになる
- seq-cls変換版（`tomaarsen/Qwen3-Reranker-0.6B-seq-cls`）: `classifier model type is not supported for Qwen3` で起動できない

llama.cppはQwen3-Rerankerの `--reranking` に対応しており、LLMサービスと同じイメージで運用できるため、こちらを採用した。

## 1. 起動確認

```bash
bash -c 'source ./app/scripts/lib.sh && compose up -d reranker'   # リポジトリの一番上で
cd app
docker compose ps reranker      # healthy になること
docker compose logs reranker    # "listening on http://0.0.0.0:80" が出ること
```

初回起動時は、モデル（約640MB）のダウンロードが入る。

## 2. 動作確認

```bash
docker run --rm --network app_default curlimages/curl -s -X POST http://reranker:80/v1/rerank \
  -H 'Content-Type: application/json' \
  -d '{"query":"PCRがうまく増幅しないときの対処",
       "documents":["アニーリング温度を下げる、プライマー設計を見直す、Mg濃度を調整する。",
                    "研究室の忘年会は12月に行います。",
                    "遠心機のローターは使用後に洗浄すること。",
                    "PCR産物が出ない場合、テンプレートDNAの品質を確認する。"],
       "top_n":4}'
```

`results` が `relevance_score` の降順で返る。スコアは0〜1の範囲。

実機での結果（CPU、`compose.cpu.yaml`）: PCR関連の2件が0.977 / 0.972、無関係な2件は0.0002未満で、正しく並べ替えられた。
スコアが0〜1でよく分離するため、RAGで「根拠がない」と判定するしきい値にそのまま使える。

## 3. GPU機での確認（未実施）

GPU機（本番相当: RTX 3090 24GB）で、次を確認する。

- [ ] `reranker` が `healthy` になり、ログにCUDAデバイスが表示される
- [ ] 上記2の `/v1/rerank` が応答する
- [ ] 候補20件（各約1000字）のrerankにかかる時間（目安: 1秒以内）
- [ ] `embedding` + `reranker` + `llm` の同時稼働時のVRAM使用量（`nvidia-smi`）

```bash
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

## 4. メモリの上限（`--cache-ram`、Issue #150）

llama.cppは、過去の入力の計算結果をメモリにためる（指定しないと8192MiBまで）。今の版（b11277）のコードでは、
ためた結果を読み出すのは文章の生成だけで、Rerankでは使われない。そのため `--cache-ram 0` でためないようにする。

手元での比較（2027-01-01。Windows版の同じ版b11277、候補5件・各300字以内、`--ubatch-size 512`）:

- メモリ: 指定なしは1回ごとに約70MiB増えた（4回で測定を打ち切り）。`0` は12回とも増えなかった
- 応答時間: 1回約2秒で、目立った差はない
- 点数: 最大0.036ずれ、0.001前後で並ぶ候補の順位が1か所入れ替わった。候補を1件ずつ計算した値とは、どちらの指定でも
  同じ程度ずれるため、複数の候補をまとめて計算するときの誤差とみている

本番と同じ候補20件・CUDA版では未確認。

## 既知の制約

- CPUでは遅い。候補20件（各約550字）で約177秒かかった（WSL2、RAM 7.7GB）。RAM 8GB程度の開発機では
  rerankerを起動せず、単体テスト（モック）で開発する（[cpu-dev-setup.md](cpu-dev-setup.md) 参照）。
