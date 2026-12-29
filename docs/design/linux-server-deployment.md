# Linuxサーバ導入・動作確認手順書（Issue #28）

これまでの開発・検証はWindows/WSL2環境で行ってきた。本手順書は、実際のLinuxサーバへ
Chikenを導入し、同一LAN内のWindows PCから `https://knowledge.lab.local` へ問題なく
アクセスできることを確認するための手順をまとめたものである。

**対象読者**: サーバへの初回導入作業を行う研究室メンバー。

**本手順書のスコープ**: 動作確認できる状態までの導入に限定する。以下は対象外。

- バックアップ・復元（[scripts-usage.md](scripts-usage.md) 6節・[restore-guide.md](restore-guide.md) を参照）
- `/srv/chiken` への本番向けディレクトリ構成の正式運用（`docs/system_design_v1.4.md` 4.2節）。
  ただし正本データの保存先の指定（4節）は本手順に含める
- 開発環境（WSL2）から本番環境へのデータ移行

## 0. 前提

- 対象サーバ: Ubuntu LTS系（`docs/system_design_v1.4.md` Phase 0）
- サーバは研究室LANに接続済みで、LAN内の他端末（Windows PC）から到達できること
- サーバへSSH等で管理者権限（sudo）でログインできること

## 1. サーバの固定IP確認

サーバのIPアドレスが変わるとWindows PC側のhosts設定が壊れるため、ルーターでのDHCP予約、
または静的IP設定によりサーバのLAN内IPアドレスを固定しておく。

```bash
ip -4 addr show scope global | grep inet
```

以降の手順で使う `<サーバのLAN内IP>` はここで確認した値を使う。

## 2. Docker / Docker Composeのインストール

Docker公式ドキュメントに従いインストールする（既にインストール済みの場合はスキップ）。

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
```

`usermod` 実行後は一度ログアウト・再ログインする（`docker`コマンドを`sudo`無しで使うため）。

```bash
docker --version
docker compose version
```

両方ともバージョンが表示されることを確認する。

## 2.5 NVIDIAドライバのセットアップ

embeddingサービス（`text-embeddings-inference:cuda-1.9`）はCUDA 12.9以上を要求するため、
ドライババージョン **570以上** が必要である。

```bash
nvidia-smi  # CUDA Version が 12.9 以上であればスキップ可
```

古いドライバが入っている場合は以下の手順で更新する。

```bash
# 既存ドライバの削除（535系など旧バージョンと競合するため先に削除が必要）
sudo apt remove --purge 'nvidia-*' 'libnvidia-*'
sudo apt autoremove

# 570のインストール
sudo apt update
sudo apt install nvidia-driver-570

sudo reboot
```

再起動後、`nvidia-smi` で `CUDA Version: 12.9` 以上になっていることを確認する。

**補足**: ドライバは後方互換性があるため、既存のCUDA 11.x系コンテナ（研究員の開発環境等）は
ドライバ更新後もそのまま動作する。ただし更新作業中はサーバを再起動するため、
**他のユーザーへ事前に告知**してから実施すること。

## 3. リポジトリの取得

```bash
git clone -b <リリースブランチ> https://github.com/Mugi323/chiken.git chiken
cd chiken/app
```

`<リリースブランチ>` は [README](../../README.md#リリースブランチ) に書かれた今の安定版を指定する。`main` は開発用のため使わない。
導入後に新しい版へ切り替える手順は [release-guide.md](release-guide.md) を参照。

## 4. 初回セットアップと起動

`app/scripts/start.sh` を実行すると、`config/docker.env` / `config/authentik.env` が
無ければ自動生成した上で全コンテナが起動する（詳細: [scripts-usage.md](scripts-usage.md)）。

正本データ（Outline・AuthentikのDBと添付ファイル）は `/srv/chiken/data` に保存する
（[data-dir-setup.md](data-dir-setup.md)）。起動前に保存先を用意し、`config/docker.env` を生成する。

```bash
sudo mkdir -p /srv/chiken/data
sudo chown "$USER" /srv/chiken/data
./scripts/setup.sh --no-up
```

生成された `config/docker.env` の `CHIKEN_DATA_DIR=` の行に保存先を書く。

```bash
CHIKEN_DATA_DIR=/srv/chiken/data
```

```bash
./scripts/start.sh
```

- **開発環境（WSL2）の `docker.env` / `authentik.env` をコピーしてはいけない。** 本番サーバでは
  `start.sh` に新規生成させ、開発環境とは別のシークレットを使う。
- `docker compose ps` で全サービスが `healthy` または `running` になっていることを確認する。

## 5. Authentikの初期設定

[authentik-setup.md](authentik-setup.md) の手順に従い、以下を行う。

1. Authentik管理者アカウントの作成
2. Outline用OIDC Provider / Applicationの作成（Redirect URIは `https://knowledge.lab.local/auth/oidc.callback`）
3. 控えたClient ID / Client Secretを `config/docker.env` の `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` に設定
4. リポジトリの一番上のフォルダで次を実行し、Outlineに反映（`docker compose up` は直接使わない。
   [scripts-usage.md](scripts-usage.md) の7節）

   ```bash
   bash -c 'source ./app/scripts/lib.sh && compose up -d --force-recreate outline'
   ```

この時点ではまだ名前解決・証明書信頼ができていないため、サーバ自身のhostsファイルへ
一時的に `127.0.0.1 knowledge.lab.local` `127.0.0.1 auth.lab.local` を追記し、サーバ上の
ブラウザ（またはSSHポートフォワード経由）で確認するか、7節以降を先に行ってから戻ってくる。

### サーバにGUI/画面が無くSSHアクセスのみの場合

サーバ自身にブラウザが無い場合は、SSHのローカルポートフォワードで手元PCのブラウザから
Authentikの管理画面へアクセスする。

```bash
# 手元PCから（<ユーザー>・<サーバIP>は実際の値に置き換える）
ssh -L 8443:localhost:443 <ユーザー>@<サーバIP>
```

手元PCの hosts ファイル（Windowsなら `C:\Windows\System32\drivers\etc\hosts`、
macOS/Linuxなら `/etc/hosts`）に一時的に以下を追記する。

```
127.0.0.1 auth.lab.local
```

ブラウザで `https://auth.lab.local:8443/` を開くとAuthentikの管理画面に到達できる。
ルートCA未配布の段階のため証明書エラーが出るが、この初期セットアップ限定の一時的な
操作なので警告を許可して進めてよい。設定完了後、hosts追記は元に戻し、SSHトンネルも
切断してよい（8・9節でのクライアントへの正式なルートCA配布・hosts設定とは無関係）。

> **注意: OutlineはこのSSHトンネル経由では利用できない。**
> Outlineはログイン時のリダイレクト先を `URL=https://knowledge.lab.local`（ポート番号なし）
> から組み立てるため、`https://knowledge.lab.local:8443/` でトップページは表示できても、
> ログインで `https://knowledge.lab.local/auth/oidc`（手元PCの443番）へ飛ばされ
> `ERR_CONNECTION_REFUSED` になる。共同編集のWebSocket（`wss://knowledge.lab.local`）も同様。
> トンネルはAuthentik管理画面の初期設定専用とし、Outlineの動作確認はLAN内のPCから
> 8・9節の手順（hostsにサーバのLAN内IPを設定）で `https://knowledge.lab.local/` に直接
> アクセスして行う。トンネル用に手元PCのhostsへ書いた `127.0.0.1` の行は必ず元に戻すこと
> （`setup-client.bat` は同名エントリを置き換えるので、実行すれば上書きされる）。

## 6. ホストファイアウォール設定

LAN外からのアクセスを遮断する（詳細: [reverse-proxy-setup.md](reverse-proxy-setup.md) 2節）。

```bash
sudo ufw allow from <LAN内サブネット> to any port 80
sudo ufw allow from <LAN内サブネット> to any port 443
sudo ufw deny 80
sudo ufw deny 443
sudo ufw enable
sudo ufw status
```

`<LAN内サブネット>` は研究室LANの実際のCIDR（例: `192.168.1.0/24`）に置き換える。

## 7. サーバ再起動時の自動起動確認

`compose.yaml` の各サービスは `restart: unless-stopped` のため、Dockerデーモンが起動すれば
コンテナも自動的に復帰する。Dockerサービス自体がOS起動時に有効化されているか確認する。

```bash
sudo systemctl is-enabled docker
```

`enabled` と表示されない場合は以下で有効化する。

```bash
sudo systemctl enable docker
```

可能であればサーバを実際に再起動し、`docker compose ps` で全コンテナが自動復帰することを
確認する。

## 8. ルートCA証明書の取り出しとクライアント配布物の準備

[reverse-proxy-setup.md](reverse-proxy-setup.md) 3節の手順で証明書を取り出す。

```bash
cd ~/chiken/app
docker compose exec caddy cat /data/caddy/pki/authorities/local/root.crt > chiken-root-ca.crt
```

`app/scripts/setup-client.bat` をコピーし、冒頭の `HOST_IP` を1節で確認した
`<サーバのLAN内IP>` に書き換える。

```bat
set HOST_IP=192.0.2.1
```
↓
```bat
set HOST_IP=<サーバのLAN内IP>
```

`chiken-root-ca.crt` と書き換え済みの `setup-client.bat` を同じフォルダにまとめ、
研究室内共有フォルダ等でWindows PCへ配布する。

## 9. Windows PC側のセットアップと接続確認

各Windows PCで、配布された2ファイルを同じフォルダに置き、`setup-client.bat` を
**管理者として実行**する。完了後、ブラウザを再起動して `https://knowledge.lab.local` に
アクセスし、証明書エラーなくOutlineのログイン画面が表示されることを確認する。

`setup-client.bat` はhostsに既にある同名エントリ（`127.0.0.1` 向けや旧IP向け）を削除してから
`HOST_IP` の行を追記し直す（元のhostsは `hosts.chiken.bak` としてhostsと同じフォルダに退避される）。
そのためサーバのIPが変わった場合も、`HOST_IP` を書き換えたバッチを再実行すればよい。
`HOST_IP` が初期値 `192.0.2.1` のままだとエラーで停止する。

接続対象はLAN内（研究室ネットワーク）のPCのみ。ログインには各メンバーのAuthentikユーザーが
必要なので、配布前にAuthentik管理画面で作成しておく。

macOS/Linuxクライアントの場合は、[reverse-proxy-setup.md](reverse-proxy-setup.md) 3.3節の
手動手順に従う。

## 10. 動作確認チェックリスト

- [ ] `docker compose ps` で全サービスが起動していること
- [ ] `/srv/chiken/data/outline/postgres` 等にデータが作られていること（4節）
- [ ] サーバ再起動後もコンテナが自動復帰すること（7節）
- [ ] LAN内のWindows PCから `https://knowledge.lab.local/` に証明書エラーなくアクセスでき、
      Outlineのログイン画面が表示されること
- [ ] 「Authentikでログイン」からOIDCログインが成功し、Outlineへ入れること
- [ ] `http://knowledge.lab.local/` へアクセスした場合、自動的に `https://` へリダイレクト
      されること
- [ ] LAN外（研究室LANに接続していない回線）からサーバへアクセスできないこと
- [ ] 複数台のWindows PCで`setup-client.bat`実行→接続確認ができること

## 11. 既知の制約・今後の課題

- バックアップは自動では有効にならない。導入後に [scripts-usage.md](scripts-usage.md) 6節の手順で、保存先とcronを設定する
  （復元は [restore-guide.md](restore-guide.md)）。設定するまでは、障害時にデータを失う。
- `/srv/chiken` 配置等の本番向けディレクトリ構成は正本データ（`/srv/chiken/data`、4節）のみ
  適用済み。リポジトリはclone先に置き、検索索引・モデルキャッシュ・証明書はDocker named volumeで
  運用している。
- サーバのLAN内IPが変わった場合、Windows PC側のhosts設定・ルートCA信頼は影響を受けない
  （hosts側のIP更新のみで足りる）が、`caddy-data` named volumeを削除した場合はルートCAが
  再生成されるため、8〜9節の手順をやり直す必要がある。
