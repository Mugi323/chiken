# chiken-indexer の設定・動作確認（Issue #32）

`app/indexer/` に追加したPythonサービス。Outlineの「全員閲覧可Collection」内の公開済み文書を
定期的にEmbeddingし、Qdrant（Issue #30）へ格納する。

## 1. Outline APIキーの発行

1. `https://knowledge.lab.local` へ管理者アカウントでログインする。
2. `Settings → API & Apps` を開き、新しいAPIキーを発行する（名前は `chiken-indexer` 等、
   識別しやすいものにする）。
3. 発行されたキーを `config/docker.env` の `OUTLINE_API_TOKEN` に設定する。
   **APIキーはOutlineの全データへアクセスできるため、パスワードと同様に扱うこと。**
4. リポジトリの一番上のフォルダで次を実行して反映する（`docker compose up` を直接使わない理由は
   [scripts-usage.md](scripts-usage.md) の7節）。

   ```bash
   bash -c 'source ./app/scripts/lib.sh && compose up -d --force-recreate indexer'
   ```

`docker.env` は `.gitignore` 対象のため、この値がGit管理下に入ることはない。

## 2. Collectionの公開設定について

indexerは、CollectionのデフォルトアクセスがOFFではない（`permission` が
`read`/`read_write` の）Collectionのみを索引対象にする。Outlineの
Collection設定画面で「ワークスペースの全員がアクセス可能」になっているCollectionが対象。
招待制・グループ限定のCollectionは索引化されない（design書7.3節、権限フィルタ未完成のため）。

## 3. 動作確認

```bash
docker compose logs -f indexer
```

初回サイクルで対象Collection数・索引更新した文書のログが出力される
（`索引対象Collection数: N`、`索引更新: document_id=... title=... chunks=N`）。

Qdrant側にデータが入ったことを確認する場合は
[search-infra-setup.md](search-infra-setup.md) の手順でQdrantのcollectionsエンドポイントを
確認するか、以下でpoint数を確認する。

```bash
docker compose run --rm --no-deps --entrypoint sh outline -c \
  "wget -qO- --header='api-key: <QDRANT_API_KEYの値>' \
   http://qdrant:6333/collections/chiken_documents"
```

`points_count` が0より大きければ索引化されている。

### 失敗時の動作

- 1文書の索引更新に失敗しても、残りの文書の処理は続ける。失敗した文書は古い索引のまま検索でき、
  次回のサイクルで再試行する（ログに `索引更新に失敗しました` と文書IDが出る）。
- Outlineからの一覧取得に失敗した場合は、そのサイクルを中断する。取得できなかっただけの文書を
  誤って索引から消さないため。

## 4. パラメータ調整

`config/docker.env` で以下を調整できる。

- `INDEXER_INTERVAL_SECONDS`: 索引化サイクルの間隔（秒）。既定600秒。
- `INDEXER_CHUNK_SIZE` / `INDEXER_CHUNK_OVERLAP`: Chunkingの目標文字数・オーバーラップ。
  初期値であり、検索評価（Recall@k、design書11章）の結果に応じて調整する前提。

## 5. 評価用に文書を固定する（Issue #143）

検索やAI回答の変更前後を同じ条件で比べるために、文書を1つのファイルに書き出し、そこから何度でも索引を作れる。
普段の索引化（Outlineから定期的に読む動作）は変わらない。

> **書き出したファイルには、研究室の文書がそのまま入る。** リポジトリの外に置き、Issue・PR・コミットに入れない。
> 元の文書が非公開になったり削除されたりしたら、ファイルと、そこから作った索引も消す。

### 5.1 書き出す

indexerと同じく、全員が閲覧できるCollectionの公開済み文書だけを、読み取りだけで取り出す。
検証環境を本番のDockerネットワークにつながずに済むよう、利用者と同じ入口（Reverse Proxy）から取得する。

1. Outlineで、書き出し専用のAPIキーを発行する（1節と同じ画面）。使い終わったら削除する。
2. 保存先のフォルダ（以下 `<保存先>`）をリポジトリの外に作り、内部CAの証明書 `chiken-root-ca.crt` を置く
   （取り出し方は [reverse-proxy-setup.md](reverse-proxy-setup.md)）。
3. 同じフォルダに `export.env` を作り、自分だけが読めるようにする（`chmod 600`）。

   ```
   OUTLINE_INTERNAL_URL=https://knowledge.lab.local
   OUTLINE_API_TOKEN=<発行したキー>
   SSL_CERT_FILE=/work/chiken-root-ca.crt
   ```

4. 検証用にcloneしたフォルダの一番上で実行する（Chikenを動かしているサーバで実行する場合）。

   ```bash
   docker build -t chiken-indexer-tools app/indexer
   docker run --rm --user "$(id -u):$(id -g)" --add-host knowledge.lab.local:host-gateway \
     --env-file <保存先>/export.env -v <保存先>:/work chiken-indexer-tools \
     python -m chiken_indexer.document_file /work/documents-v1.json
   ```

文書の件数と「文書の版」が表示される。版は内容から計算した値で、内容が同じなら、いつ書き出しても同じになる。
既にあるファイルには上書きしない。

### 5.2 書き出した文書から索引を作る

indexerのコンテナで次を実行する。1回だけ索引を作って終わり、失敗した文書があれば終了コードが1になる。

```bash
python -m chiken_indexer.main --documents-file <ファイル>
```

- `QDRANT_COLLECTION` を、既定の `chiken_documents` 以外にする。ファイルにない文書は索引から消えるため、
  既定の名前のままではエラーで止まる。
- **チャンク設定やEmbeddingのモデルを変えて比べるときは、毎回新しい `QDRANT_COLLECTION` にする。** 更新の判定は
  文書の内容だけを見るため、同じ索引を使うと古い設定のチャンクが残る。
- `URL` は本番と同じ値にする。違うと、質問集の正解のURLと一致しない。
- ファイルが空・壊れている・書き出した後に変わっている場合は、索引に触れずにエラーで止まる。

Outlineから1回だけ索引を作って終わらせたいときは、`--documents-file` の代わりに `--once` を付ける。

## 既知の制約

- 差分判定は文書全体（タイトル・URL・本文）のcontent_hashのみで行う。1段落だけの変更でも文書全体を再Chunking・
  再Embeddingする（文書単位より細かい差分検出は未実装）。
- 索引化は全文書を毎サイクル走査する（Outline側の更新イベントを購読するWebhook方式ではない）。
  文書数が非常に多い場合はサイクル時間が伸びる可能性がある。
- 本Issueの時点で実際のOutlineインスタンス・Qdrant・Embeddingサービスに対する
  end-to-endの起動確認は未実施（開発環境にDockerが無いため）。ユニットテスト
  （`pytest`、Outline API/Embedding APIはモック）のみ実施済み。実サーバでの動作確認が別途必要。
