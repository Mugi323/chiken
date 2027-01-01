# 検証環境（ステージング）の準備と起動（Issue #144）

本番と同じサーバで、本番のコンテナ・Volume・設定に触れずに、検索・RAG・LLMの変更を試すための環境。
`app/scripts/staging.sh` だけで操作する。使うときだけ起動し、終わったら止める。

| | 本番 | 検証環境 |
|---|---|---|
| スクリプト | `start.sh` / `stop.sh` / `setup.sh` | `staging.sh` |
| プロジェクト名 | `app`（フォルダ名から決まる） | `chiken-staging`（`-p` で固定） |
| 構成 | `compose.yaml` | `compose.staging.yaml`（版と起動設定は `compose.yaml` から引き継ぐ） |
| 設定 | `config/docker.env` など | `config/staging.env` |
| ポート | 80・443 | 公開しない |

含めるのは `qdrant`・`indexer`・`api`・`eval`・`embedding`・`reranker`・`llm` だけ。OutlineやAuthentikは動かさない。
CPU・GPU・ディスクは本番と共有するため、完全な分離ではない。

## 0. 必ず守ること

- **本番とは別のフォルダにcloneして使う。** 本番のフォルダではブランチを切り替えない。`config/docker.env` があるフォルダでは起動しない。
- `compose.staging.yaml` を `docker compose` に直接渡さない。起動前の確認を通らず、本番を操作するおそれがある。
- GPUは研究室のほかの利用者と共有している。長く使うときは事前に知らせ、本番の利用が少ない時間に行う。
- 異常があれば、まず `staging.sh stop` で検証側を止める。
- 文書・質問集・結果・`staging.env` を、Issue・PR・コミットに入れない。

## 1. 準備

前提: `docker compose`（v2.24以降）、`python3`（3.9以降）、`openssl`、`nvidia-smi`。

```bash
git clone -b <試すブランチ> https://github.com/Mugi323/chiken.git chiken-staging
cd chiken-staging
./app/scripts/staging.sh setup <保存先>
```

`<保存先>` はリポジトリの外の絶対パス（例: `/home/<ユーザー>/chiken-staging-data`）。`documents/`（文書）・
`questions/`（質問集）・`results/`（結果）ができる。`staging.env` の認証情報は自動で作る。本番の `docker.env` はコピーしない。

## 2. 使い方

```bash
./app/scripts/staging.sh check                                  # 起動前の確認だけ
./app/scripts/staging.sh start                                  # 推論3つとも起動
./app/scripts/staging.sh start --inference embedding,reranker   # 選んだ推論だけ起動（noneで推論なし）
./app/scripts/staging.sh status                                 # コンテナ・メモリ・GPUメモリ・Volume
./app/scripts/staging.sh stop llm                               # 1つだけ止める
./app/scripts/staging.sh stop                                   # すべて止める（索引とモデルは残る）
./app/scripts/staging.sh delete                                 # コンテナとVolumeを削除（保存先のファイルは残る）
```

`start --inference` は、既に動いているほかの推論を止めない。止めるときは `stop <サービス>` を使う。
初回はモデル（約7GB）をダウンロードする。本番のモデルのVolumeは使わない。

索引作りと評価は、保存先に置いたファイルの名前で指定する。`index` には Issue #143 の変更が必要
（文書の書き出し方は、#143 で [indexer-setup.md](indexer-setup.md) に追加する）。

```bash
./app/scripts/staging.sh index documents-v1.json
./app/scripts/staging.sh eval questions.yaml --mode semantic,hybrid --rag --output /app/results/before.json
```

索引の設定を変えて比べるときは、`staging.env` の `QDRANT_COLLECTION` を新しい名前にし、`start` をやり直してから `index` を実行する。

`eval` は、実験条件（コードの版・文書の版・索引・モデル・設定）を調べて結果に残す（Issue #145、項目は
[search-eval-setup.md](search-eval-setup.md) の6節）。正しく残すために、次のことを守る。

- コードや `staging.env` を変えたら `start` をやり直す。結果には、動いている `api` の条件が残る。
- 索引は `staging.sh index` で作る。作ったときの条件を `<保存先>/indexes/<索引の名前>.json` に残し、評価のときに読む。
  作り直しに失敗した索引や、Volumeを消す前の記録は使わず、「不明」とする。
- チャンク設定やEmbeddingを変えたのに同じ索引の名前を使うと、前の設定のチャンクが残る。注意を表示し、
  違っていた条件を「不明」とする。

`eval` は、評価中のGPUメモリも約1秒ごとに記録する（Issue #146、[search-eval-setup.md](search-eval-setup.md) の7節）。
記録中は `results/` に `.gpu.` で始まる一時ファイルができ、終わると消える。強制終了で残ったものは消してよい。

`index` と `eval` は、毎回モデルファイルのハッシュを計算する。かかる時間は実機では未確認。

## 3. 起動前の確認

`start`・`index`・`eval` は、次のどれかに当てはまると、理由を表示して起動しない（`app/staging/check.py`）。

- プロジェクト名・Volume・ネットワークが `chiken-staging` のものではない
- ポートを公開している、ホストのネットワークを使っている、含めないサービスがある
- 本番の設定ファイルを読んでいる、`staging.env` に本番用の項目（`CHIKEN_DATA_DIR` など）がある
- `CHIKEN_STAGING_DIR` が、リポジトリの中にある、または本番の保存先と重なっている
- メモリの上限や `--cache-ram` の指定がない
- GPUメモリ・メモリ・ディスクの空きが足りない、または調べられない

必要な空き（`staging.env` で変えられる）:

| 対象 | 必要な量 | 3つとも起動するとき |
|---|---|---|
| GPUメモリ | 起動する推論の見込み + 残す量（2,048MiB） | 12,748MiB |
| メモリ | 起動するコンテナの上限の合計 + 残す量（1,024MiB） | 10,752MiB |
| ディスク | 51,200MiB | 51,200MiB |

本番が使っている分は、空きから既に引かれている。同じ推論を本番で使ったまま起動できるかを、この空きで判断する。

## 4. メモリの上限

| サービス | 上限 | `--cache-ram` |
|---|---|---|
| `llm` | 4GiB | 2,048MiB |
| `reranker` | 2GiB | 0（ためない） |
| `embedding` | 2GiB | — |
| `qdrant` | 1GiB | — |
| `api`・`indexer`・`eval` | 各512MiB | — |

- llama.cppは過去の入力の計算結果をメモリにためるため、量を決めておく。値は本番に付ける予定の値（#150）に合わせた。
  `--cache-ram` と同じ設定の環境変数 `LLAMA_ARG_CACHE_RAM` で渡す（コマンドの引数があれば、そちらが優先される）。
- 上限に達したコンテナは強制終了され、自動では起動し直さない。`docker inspect` の `OOMKilled` で分かる。
- 値は見積もりで、実機では未確認。比較の間は同じ値にする。

## 5. 実機での確認（初回）

本番の利用が少ない時間に行う。コマンドは、検証用にcloneしたフォルダで1行ずつ実行する。

1. 本番の状態を控える。次の関数は読み取りだけを行う。

   ```bash
   snapshot() { docker ps -aq --filter label=com.docker.compose.project=app | xargs docker inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}} {{.RestartCount}} {{index .Config.Labels "com.docker.compose.config-hash"}}' | sort; docker volume ls -q --filter label=com.docker.compose.project=app | sort | xargs docker volume inspect -f '{{.Name}} {{.CreatedAt}} {{.Mountpoint}}'; (cd <本番のフォルダ> && git status -sb && sha256sum app/compose*.yaml app/config/*.env); }
   snapshot > ~/chiken-before.txt
   ```

   コンテナとVolumeが並んでいることを `cat ~/chiken-before.txt` で確かめる。空なら、本番のプロジェクト名が `app` ではないので中止する。
2. `COMPOSE_PROJECT_NAME=app ./app/scripts/staging.sh check` が「起動前の確認に通りました」で終わる。
3. `COMPOSE_PROJECT_NAME=app ./app/scripts/staging.sh start` で3つとも起動し、すべて `healthy` になる。
   初回はダウンロードに時間がかかり、途中で `unhealthy` と判定されて失敗の表示になることがある。
   `docker compose -p chiken-staging logs llm` で進んでいれば、待ってから `start` をやり直す。
4. 検証用の推論3つに1回ずつ送る。`200` が3つ出れば成功。

   ```bash
   docker compose -p chiken-staging exec -T api python -c "import os,httpx; h={'Authorization':'Bearer '+os.environ['LLAMA_API_KEY']}; p=lambda u,j: print(u, httpx.post(u,json=j,headers=h,timeout=120).status_code); p('http://embedding/embed',{'inputs':['テスト']}); p('http://reranker/v1/rerank',{'query':'首都','documents':['東京','りんご']}); p('http://llm/v1/chat/completions',{'messages':[{'role':'user','content':'日本の首都は？'}],'max_tokens':64})" </dev/null
   ```

5. 3つとも動いている間に、本番の画面で検索とAI回答を1回ずつ使い、`staging.sh status` の結果（GPUメモリとメモリ）を記録する。
6. `snapshot | diff ~/chiken-before.txt -` を、起動後・`staging.sh stop` の後・`staging.sh delete` の後に実行し、毎回何も表示されない。

本番の応答がおかしいときは、`./app/scripts/staging.sh stop` で検証側をすべて止める。

## 既知の制約

- 推論の共用（本番の推論を使う）には対応していない（#148）。
- 空きを調べてから起動するまでの間に、ほかの利用者がGPUを使い始めた場合は防げない。
- 別の場所にある本番の認証情報を手で `staging.env` に書き写した場合は見つけられない。
- 本番の保存先との重なりは、環境変数 `CHIKEN_DATA_DIR` と `/srv/chiken/data` だけを調べる。ほかの場所に保存している場合は、自分で確かめる。
- `delete` は、作ったイメージ（`chiken-staging-api` など）を残す。不要なら `docker image rm` で名前を指定して消す。
