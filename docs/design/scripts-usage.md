# 起動・停止スクリプトの使い方（app/scripts/）

Issue #24で追加した `app/scripts/` 配下のスクリプトにより、`app/compose.yaml` の初回セットアップから
日常的な起動・停止までをコマンド1つで行える。

前提: `docker` / `docker compose`（v2）/ `openssl` / `bash` が使えること。

## 0. ファイル構成

- `setup.sh` — `config/docker.env` / `config/authentik.env` の初回生成（シークレット・DBパスワード自動生成）
- `start.sh` — `setup.sh` を確認した上で `docker compose up -d` する（日常の起動用）
- `stop.sh` — `docker compose down` する（日常の停止用。データは保持）
- `lib.sh` — 上記3スクリプトが共有する内部ヘルパー（直接実行しない）

## 1. 初回セットアップ: `setup.sh`

```bash
./app/scripts/setup.sh
```

- `config/docker.env` / `config/authentik.env` が無ければ、対応する `*.example` からコピーし、
  `openssl rand` でシークレット・DBパスワードを生成して埋め込む。
  - OutlineのDBパスワードとAuthentikのDBパスワードは別々の値を生成する。
  - `docker.env` の `POSTGRES_PASSWORD` と `DATABASE_URL` 内のパスワードは同じ値になる。
  - `authentik.env` の `POSTGRES_PASSWORD` と `AUTHENTIK_POSTGRESQL__PASSWORD` は同じ値になる。
- **既にファイルが存在する場合は一切変更しない。** 何度実行しても安全（再実行してよい）。
- `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` は空のまま残る。Authentik管理画面でOutline用の
  Provider/Applicationを作成した後、手動で設定する（[authentik-setup.md](authentik-setup.md) 参照）。
- `/etc/hosts` に `knowledge.lab.local` / `auth.lab.local` が無い場合は警告を表示するのみで、
  自動編集は行わない（sudo権限が必要なため）。手動での追記手順は
  [reverse-proxy-setup.md](reverse-proxy-setup.md) を参照。
- 末尾で `docker compose up -d` を実行するかどうか確認される（対話端末の場合）。
  - `--up`: 確認なしで起動する
  - `--no-up`: セットアップのみ行い起動しない

## 2. 日常の起動: `start.sh`

```bash
./app/scripts/start.sh
```

内部で `setup.sh --no-up` を呼び出した後（envが既にあれば即座にスキップされる）、
`docker compose up -d` を実行し、`docker compose ps` を表示する。新規クローンでもこのコマンド
1つで起動できる。

## 3. 日常の停止: `stop.sh`

```bash
./app/scripts/stop.sh
```

`docker compose down` を実行する（`-v` は付けない。named volume＝蓄積したOutline/Authentikの
データは保持される）。

### データを完全に削除する場合（要注意・元に戻せません）

```bash
./app/scripts/stop.sh --reset-data
```

`storage-data` / `database-data` / `authentik-database-data` / `authentik-data` / `caddy-data` /
`qdrant-data` / `embedding-model-cache` / `llm-model-cache` / `reranker-model-cache` の全named volumeを削除して停止する。対話端末では
`delete` という文字列の入力一致を要求する。
CI等の非対話環境から実行する場合は `--yes` を明示的に付けない限り拒否される
(`./app/scripts/stop.sh --reset-data --yes`)。

## 4. GPU非搭載の開発機: `CHIKEN_CPU=1`

どのスクリプトも、環境変数 `CHIKEN_CPU=1` を付けるとCPU用のoverride `app/compose.cpu.yaml` を重ねて
`docker compose` を実行する（例: `CHIKEN_CPU=1 ./app/scripts/start.sh`）。詳細は
[cpu-dev-setup.md](cpu-dev-setup.md) を参照。

## 5. 正本データの保存先を指定する: `CHIKEN_DATA_DIR`

`app/config/docker.env` に `CHIKEN_DATA_DIR`（絶対パス）を書くと、override `app/compose.data.yaml` を重ね、
Outline・Authentikの正本データ（DB・添付ファイル）をnamed volumeではなくそのディレクトリ配下に保存する
（例: `CHIKEN_DATA_DIR=/srv/chiken/data`）。同名の環境変数が設定されていればそちらを優先する。`start.sh` は起動前にディレクトリの
作成と所有者の設定も行う。`stop.sh --reset-data` はこのディレクトリを削除しない。詳細は
[data-dir-setup.md](data-dir-setup.md) を参照。

## 6. バックアップ: `backup.sh`（暫定）

`app/config/docker.env` の `CHIKEN_BACKUP_DIR`（絶対パス）配下に、`YYYY-MM-DD_HHMMSS/` のスナップショットを作り
`latest` を最新へ向ける。中身は Outline・Authentik の `pg_dump -Fc`、Outline の添付ファイル、Authentik のデータ、
`config/*.env`（シークレットを含むが、運用方針として誰でも読める権限で保存）。前回から変わらないファイルは `rsync --link-dest` の
ハードリンクで共有するため、増える容量は差分だけ。`CHIKEN_BACKUP_KEEP`（既定7）より古いものは削除する。
Qdrant・モデルキャッシュ・Caddyの証明書は再生成できるため対象外。

現在は cron で毎日 3:30 に実行している（ログは `logs/backup.log`）:

```
30 3 * * * /home/user/web_app/chiken/app/scripts/backup.sh >> /home/user/web_app/chiken/logs/backup.log 2>&1
```

終わると、成功・失敗の日時を `app/portal/backup-status.json` に書く。失敗したときはすぐに、cronが動かないなどで
26時間以上成功していないときは時間がたった時点で、ポータルに警告が出る。次に成功すると消える。
警告が出たときは、次の順に確認する。

1. `tail -n 30 logs/backup.log` で、最後の実行のエラーを確かめる（新しい記録がなければ、cronが動いていない。`crontab -l` で確認）。手動で実行して失敗したときは、ログではなく端末にエラーが出ている。
2. 保存先に書き込めるか、空き容量があるかを確かめる（NASの接続切れなど）。
3. 原因を直してから `./app/scripts/backup.sh` を実行し、「バックアップ完了」と出て、ポータルの警告が消えることを確かめる。

この機能が入った版に初めて切り替えた直後は、成功の記録がないため警告が出る。`./app/scripts/backup.sh` を1回実行すると消える。

保存先を移すときは `CHIKEN_BACKUP_DIR` の行だけ書き換える。過去分も引き継ぐ場合は、旧保存先を
`rsync -aH 旧/ 新/` でコピーする（`-H` でハードリンクを保ったまま移せる）。

復元の手順と、復元できるかを試す `restore-test.sh` の使い方は [restore-guide.md](restore-guide.md) を参照。

## 7. 一部のコンテナだけ作り直す（`docker compose up` を直接使わない）

設定を変えた後などに一部のコンテナだけを作り直すときは、リポジトリの一番上のフォルダで、`lib.sh` の `compose` を使う。

```bash
bash -c 'source ./app/scripts/lib.sh && compose up -d --force-recreate caddy'
```

`CHIKEN_DATA_DIR` を設定したサーバで `docker compose up` を直接実行すると、`compose.data.yaml` が重ならず、
Docker標準の保存先（named volume）で起動してOutlineが空に見えるおそれがある。`caddy` だけを指定しても、
依存するOutlineなどが一緒に作り直されることがある。`lib.sh` の `compose` は、保存先の設定を自動で重ねる。

- 直接使ってよい: `docker compose ps` / `logs` / `exec` / `stop <サービス名>`、手順書にある `docker compose run --rm …`
- 直接使わない: `docker compose up`（起動は `start.sh`）、`docker compose down`（停止は `stop.sh`）
- 使ってはいけない: `docker compose down -v`（データが消える）

直接実行してしまい文書が空に見えたときは、何も書き込まずに `./app/scripts/start.sh` で起動し直す。元の保存先のデータは残っている。

## 既知の制約

- OIDC値の設定と `/etc/hosts` の編集は引き続き手動（前者はAuthentik管理UI操作、後者はsudo権限が
  必要なため）。
- ここでのログはスクリプト実行時のタイムスタンプ付き標準出力のみ。コンテナが実行中に突然クラッシュ
  した場合の常時監視・ログ収集は対象外（`compose.yaml` 側の `restart: unless-stopped` に委ねる）。
