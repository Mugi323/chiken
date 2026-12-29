# AI系コンテナイメージの版の固定と更新（Issue #111）

`llm`・`reranker`・`embedding` のイメージは、`タグ@sha256:…`（digest）の形で版を固定している。
`server-cuda` のようなタグだけの指定では、同じ名前のまま中身が更新され、`docker compose pull` や
別のPCへの導入をきっかけに動作が変わることがあるため。digestを付けると、必ず同じ中身が使われる。

## 今の版

| 用途 | サービス | タグ |
|---|---|---|
| 本番（`app/compose.yaml`） | `llm`・`reranker` | llama.cpp `server-cuda-b11277` |
| 本番（`app/compose.yaml`） | `embedding` | TEI `cuda-1.8.3` |
| CPU開発（`app/compose.cpu.yaml`） | `llm`・`reranker` | llama.cpp `server-b11277` |
| CPU開発（`app/compose.cpu.yaml`） | `embedding` | TEI `cpu-1.9.4` |

本番の版は、2026-12-28にGPUサーバで動いていたもの。

## 版を上げる手順

不具合の修正や新しいモデルへの対応など、必要なときだけ上げる。
llama.cppは `llm`・`reranker` と、本番・CPU開発で同じビルド番号（`b…`）にそろえる。

1. 新しい版のタグを決める。
   - llama.cpp: <https://github.com/ggml-org/llama.cpp/pkgs/container/llama.cpp>（`server-cuda-b…` / `server-b…`）
   - TEI: <https://github.com/huggingface/text-embeddings-inference/pkgs/container/text-embeddings-inference>
2. digestを調べる。最後の方に出る `Digest: sha256:…` を控える。

   ```bash
   docker pull ghcr.io/ggml-org/llama.cpp:server-cuda-b<番号>
   ```

3. ブランチを作り、composeファイルの `image:` を `タグ@sha256:…` の形で書き換える。タグとdigestは必ず一緒に変える
   （両方あるとdigestが優先され、タグだけ変えても中身は変わらない）。上の表も更新する。
4. GPUサーバで、変えたサービスだけを入れ替える（リポジトリの一番上のフォルダで）。

   ```bash
   bash -c 'source ./app/scripts/lib.sh && compose up -d --no-deps llm reranker embedding'
   docker compose -f app/compose.yaml ps llm reranker embedding   # すべて healthy になること
   ```

5. `https://portal.lab.local/search/` で、検索とAI回答が動くことを確認する。
   品質も比べる場合は [search-eval-setup.md](search-eval-setup.md) の評価ツールを使う。
6. 問題があれば `image:` を元の版に戻し、4をもう一度実行する。問題がなければPRを出す。

**`embedding` の版を上げたとき**は、同じ文章でもベクトルの値が変わることがある。検索結果がおかしい場合は、
索引を作り直す（索引はOutlineから再構築できる）。
