# バックアップからの復元手順（Issue #16）

`app/scripts/backup.sh` のスナップショットから、Outline・Authentikを復元する手順。
バックアップの内容と取り方は [scripts-usage.md](scripts-usage.md) 6節を参照。

| やりたいこと | 読む節 |
|---|---|
| バックアップから戻せるか確かめる（本番は変更しない） | 1節 |
| サーバの故障やデータの破損から復旧する | 2節 |

## 1. 復元の練習

本番と同じバージョンの一時的なDBを作り、最新のバックアップを復元して、文書や利用者の件数を本番と比べる。
**本番のデータは読み取るだけで変更しない。** 一時的なDBは終了時に自動で削除される。
四半期に1回と、PostgreSQLのバージョンを上げたあとに実行する。

本番が起動している状態で、リポジトリの一番上のフォルダから実行する。

```bash
app/scripts/restore-test.sh
```

最後に `復元の練習に成功しました` と出れば成功。件数の差は、バックアップ後に増減した分なら問題ない。
差が大きいときや `NG` が出たときは、`logs/backup.log` にエラーがないか確認する。

別の日のバックアップを試す場合は、フォルダを指定する。

```bash
app/scripts/restore-test.sh <CHIKEN_BACKUP_DIR>/2026-01-31_033001
```

この練習で確かめるのは、DBが復元できることと、添付ファイルの数まで。画面での表示やログインは2.6節で確認する。

## 2. 本番の復旧

> **注意**: 今のOutline・Authentikのデータを、バックアップ時点の内容で**置き換える**。
> バックアップより後に書かれた文書は失われる。文書を1件消しただけなら、先にOutlineのゴミ箱と
> 履歴から戻せないか確認する。

コマンドはすべて、リポジトリの一番上のフォルダで、**同じターミナルから順番に**実行する。
エラーが出たら、次へ進まずに止める。

### 2.1 戻すバックアップを手元にコピーする

`backup.sh` は古いスナップショットを自動で削除する。復旧の途中で消えないよう、先に自動実行を止める。
`crontab -e` を開き、`backup.sh` の行の先頭に `#` を付けて保存する。

次に、戻したい日のスナップショットをコピーする（`latest` は、壊れた後のデータかもしれないので日付で選ぶ）。

```bash
ls <CHIKEN_BACKUP_DIR>
cp -a <CHIKEN_BACKUP_DIR>/<戻したい日時> ~/chiken-restore
SRC=~/chiken-restore
ls "$SRC"
```

`outline-postgres.dump`・`authentik-postgres.dump`・`outline-storage`・`authentik-data`・`config` が
あることを確認する。

### 2.2 設定ファイルを戻す（新しいサーバの場合だけ）

今のサーバをそのまま使う場合は、この節を飛ばす。

新しいサーバでは、[linux-server-deployment.md](linux-server-deployment.md) の1〜3節でDockerとリポジトリを用意し、
`setup.sh` や `start.sh` を実行する**前に**設定を戻す。DBの一部は `SECRET_KEY` で暗号化されているため、
新しく生成した設定では読めない。

```bash
cp "$SRC"/config/*.env app/config/
chmod 600 app/config/*.env
```

`CHIKEN_DATA_DIR`・`CHIKEN_BACKUP_DIR` のパスが新しいサーバに合っているか確認し、違えば書き換える。

### 2.3 アプリを止め、DBだけを起動する

まず、このターミナルで使う短縮コマンドを定義する。`CHIKEN_DATA_DIR` などの設定は自動で反映される。

```bash
dc() { bash -c 'source app/scripts/lib.sh; compose "$@"' _ "$@"; }
```

```bash
dc stop outline authentik-server authentik-worker indexer api
bash -c 'source app/scripts/lib.sh; prepare_data_dir'
dc up -d --wait postgres authentik-postgres
```

### 2.4 DBを復元する

**ここから今のデータが消える。** 今のサーバで復旧する場合は、念のため現在のDBも残しておく
（新しいサーバでは不要。DBが壊れていて失敗する場合は飛ばしてよい）。

```bash
dc exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > ~/outline-before-restore.dump
dc exec -T authentik-postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > ~/authentik-before-restore.dump
```

DBを作り直してから復元する。

```bash
restore_db() {
  dc exec -T "$1" sh -c '
    dropdb -U "$POSTGRES_USER" --if-exists --force "$POSTGRES_DB" &&
    createdb -U "$POSTGRES_USER" -T template0 "$POSTGRES_DB" &&
    pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error
  ' < "$2" && echo "復元しました: $1"
}
restore_db postgres "$SRC/outline-postgres.dump"
restore_db authentik-postgres "$SRC/authentik-postgres.dump"
```

`復元しました` が2回出れば成功。

### 2.5 添付ファイルを戻す

```bash
restore_files() {
  tar -C "$SRC/$1" -cf - . | dc run --rm -T --no-deps --user root --entrypoint sh "$2" \
    -c 'tar -C "$1" -xf - && chown -R "$2:$2" "$1"' _ "$3" "$4" && echo "戻しました: $1"
}
restore_files outline-storage outline /var/lib/outline/data 1001
restore_files authentik-data authentik-server /data 1000
```

最後の数字は、各コンテナの実行ユーザーのUID（`app/scripts/lib.sh` の `prepare_data_dir` と同じ値）。
今あるファイルのうち、バックアップに無いものは残る（文書からは参照されないため害はない）。

### 2.6 起動して確認する

```bash
app/scripts/start.sh
```

- [ ] `https://knowledge.lab.local/` に、元のアカウントでログインできる
- [ ] 文書と、文書に貼った画像・添付ファイルが表示される
- [ ] 文書を新しく作成し、保存できる
- [ ] 数十分待つと、`https://portal.lab.local/search/` の検索に文書が出る

検索索引（Qdrant）はバックアップに含まれないが、`indexer` がOutlineから自動で作り直す。

新しいサーバの場合は、次も必要になる。

- ルートCA証明書が新しくなるため、各端末で `http://<サーバのLAN内IP>/` から `setup-client.bat` を
  ダウンロードし直して実行する（[reverse-proxy-setup.md](reverse-proxy-setup.md) 3節）。
- AIモデルを再ダウンロードするため、検索とAI回答は使えるまで時間がかかる。Outlineは先に使える。

### 2.7 後片付け

- `crontab -e` で `backup.sh` の行の `#` を外し、自動バックアップを再開する（新しいサーバでは登録し直す）。
- `app/scripts/backup.sh` を手動で1回実行し、`バックアップ完了` と出ることを確認する。
- 数日使って問題がなければ、`~/chiken-restore` と `~/*-before-restore.dump` を削除する。
  パスワードなどの機密情報を含むため、残したままにしない。

## 既知の制約

- 戻せるのは、最後に成功したバックアップの時点まで（毎日1回なら、最大で約1日分の変更が失われる）。
- バックアップ時と同じか、それより新しいバージョンのOutline・Authentik・PostgreSQLへ戻す。古いバージョンには戻せない。
