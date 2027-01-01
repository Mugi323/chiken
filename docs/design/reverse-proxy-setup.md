# Reverse Proxyセットアップ手順（研究室LAN内アクセス）

Issue #14で追加したCaddyコンテナは、`knowledge.lab.local`（Outline）・`auth.lab.local`
（Authentik）・`portal.lab.local`（Outline/Search選択画面, Issue #40）宛のリクエストを
それぞれ内部のコンテナ・静的ファイルへ転送する。Chiken Search（Issue #36）・Chiken Points
（Issue #77）は、hostsに書くホスト名を増やさないよう `portal.lab.local/search/`・
`portal.lab.local/points/` にパスで配置している（Issue #90）。ただし、これらのホスト名は実在するドメインではないため、
**名前解決の設定を別途行わないとどの端末からも `knowledge.lab.local` へアクセスできない**。

前提: `app/compose.yaml` の `caddy` サービスが起動していること（`./app/scripts/start.sh`）。

## 1. 名前解決の設定

研究室に共通DNSサーバーがまだない開発・検証段階では、アクセスする各端末の hosts ファイルに
Reverse Proxyを動かしているホストPCのIPアドレスを追記する。

```
<ホストPCのLAN内IPアドレス>  knowledge.lab.local
<ホストPCのLAN内IPアドレス>  auth.lab.local
<ホストPCのLAN内IPアドレス>  portal.lab.local
```

- Windows: `C:\Windows\System32\drivers\etc\hosts`
- macOS/Linux: `/etc/hosts`
- ホストPC自身から動作確認する場合も、同様にホストPC自身のhostsファイルへ追記が必要
  （`127.0.0.1` ではなく、他端末からの見え方と揃えるためLAN内IPを指定することを推奨）。

将来、研究室に共通DNSサーバーを構築した場合は、hosts追記の代わりにDNSレコードとして
登録する（`docs/system_design_v1.4.md` Phase 0参照）。

## 2. ファイアウォール設定（LAN外からのアクセス遮断）

Reverse Proxyのポート80/443は `compose.yaml` で全インターフェースへ公開しているため、
ホストPCのファイアウォールでLAN外からのアクセスを遮断する。80番はCaddyの自動HTTPS機能に
よるHTTP→HTTPSリダイレクトと、端末初期設定ページ（3節）に使う（`docs/system_design_v1.4.md` 7.1節）。

```bash
# 例: ufwの場合。<LAN内サブネット>は実際の研究室LANのCIDRに置き換える。
sudo ufw allow from <LAN内サブネット> to any port 80
sudo ufw allow from <LAN内サブネット> to any port 443
sudo ufw deny 80
sudo ufw deny 443
```

## 3. HTTPS証明書の配布（ルートCA信頼登録）

CaddyはHTTPS化（Issue #26）にあたり、組み込みの内部CA（`tls internal`）でサーバ証明書を
自動発行する。`*.lab.local` は研究室内限定の名前のためLet's Encrypt等の公的CAは使えず、
代わりにこのCaddy内部CAのルート証明書を研究室メンバーの各端末へ一度だけ信頼登録して
もらう必要がある（登録しないとブラウザで証明書エラーが表示される）。

### 3.1 管理者側: 配布ページの確認と案内

端末の初期設定に使うファイルは、Caddyが `http://<ホストPCのLAN内IP>/` で配信する（Issue #105）。
証明書の取り出しや `HOST_IP` の書き換えは要らない。管理者は、このURLを利用者へ伝える。

| パス | 内容 |
|---|---|
| `/` | 手順とダウンロードのページ（`app/client-setup/index.html`） |
| `/setup-client.bat` | `app/scripts/setup-client.bat` の `HOST_IP` を、アクセスに使ったIPへ置き換えたもの |
| `/chiken-root-ca.crt` | Caddy内部CAのルート証明書（公開してよいもの。秘密鍵は配信しない） |

- 配信するのは、Hostヘッダーの全体がIPv4アドレスのときだけ。ホスト名やポート番号付き（`<IP>:8080` 等）の
  アクセスには配信せず、HTTPSへ転送するだけにする。ホスト名や細工した値が `setup-client.bat` に入るのを防ぐため。
- 必ず、利用者の端末から届くLAN内IPで開く。`http://127.0.0.1/` で開くと、`HOST_IP` も `127.0.0.1` になる。
- HTTPで配信するため、LAN内での改ざん（MITM）は防げない。研究室LAN内だけで使う前提とし、
  2節のファイアウォール設定を必ず行う。

既存のサーバへ反映するときは、マウントが増えているため、リポジトリの一番上のフォルダで次を実行してCaddyを作り直す。
`docker compose up` を直接使うと、データの保存先（`CHIKEN_DATA_DIR`）の設定が外れるおそれがある。

```bash
bash -c 'source ./app/scripts/lib.sh && compose up -d --force-recreate caddy'
```

### 3.2 ページを使わずに配布する場合

`app/scripts/setup-client.bat` をコピーし、`HOST_IP` を手で書き換えて配る。証明書は実行時に
サーバから取得するため、一緒に配る必要はない（同じフォルダに `chiken-root-ca.crt` があっても使わない）。
証明書を手動で登録する場合は、次のように取り出せる。

```bash
cd app
docker compose exec caddy cat /data/caddy/pki/authorities/local/root.crt > chiken-root-ca.crt
```

### 3.3 利用者側: セットアップ

Windows端末の利用者は、`http://<ホストPCのLAN内IP>/` を開いて `setup-client.bat` をダウンロードし、
**管理者として実行**する（UACプロンプトが表示される）。これにより以下が1回の実行で完了する。

- ルートCA証明書をサーバから取得（取得できなければ、何も変更せずに中止する）
- hostsファイルへの `knowledge.lab.local` / `auth.lab.local` / `portal.lab.local` 追記（名前解決）
- ルートCA証明書の信頼登録（証明書エラーの解消）

HTTPで配信する `.bat` のため、ブラウザやWindows（SmartScreen）が警告を出すことがある。
証明書の取得にはWindows標準の `curl.exe`（Windows 10 1803以降）を使う。

macOS/Linuxを使う場合は、現時点では対応スクリプトを用意していないため、
[1. 名前解決の設定](#1-名前解決の設定)のhosts追記と、配布ページから
ダウンロードしたルート証明書について、OS標準の証明書信頼登録手順
（macOS: キーチェーンアクセス、Linux: `update-ca-certificates`）を手動で行う。

## 4. 動作確認（Issue #14 / #26 完了条件）

- LAN内の別端末から `https://knowledge.lab.local/` にアクセスし、証明書エラーなく
  Outlineのログイン画面が表示されること。
- 同じ端末から `https://auth.lab.local/` にアクセスし、証明書エラーなくAuthentikの
  ログイン画面が表示されること（Outlineからのログインボタン経由のリダイレクトも
  成功すること）。
- `http://knowledge.lab.local/` へアクセスした場合、自動的に `https://` へリダイレクト
  されること。
- LAN外（例: 研究室LANに接続していない回線）から
  `http(s)://<ホストPCのグローバル/WAN側IP>/` へアクセスできないこと。
- `./app/scripts/stop.sh` → `./app/scripts/start.sh` の後も上記が再現すること
  （`caddy-data` named volumeを削除しない限り、同じルートCA・証明書が使われ続ける）。
- `http://<ホストPCのLAN内IP>/` で配布ページが開き、ダウンロードした `setup-client.bat` だけを
  Windows端末で実行して、hosts設定と証明書信頼の両方が1回で完了すること
  （Issue #105の変更後の実機での実行は未確認）。

## 5. 既知の制約

- `knowledge.lab.local` / `auth.lab.local` / `portal.lab.local` の名前解決を手動（hosts）に依存しているため、
  IPアドレスが変わった場合は各端末のhostsファイルを再度更新する必要がある
  （新しいIPの配布ページから `setup-client.bat` をダウンロードして再実行する）。
- `docker compose down -v` 等で `caddy-data` named volumeを削除すると、Caddyの
  ルートCA自体が再生成される。この場合は3節の手順で、全端末で
  再度信頼登録が必要になる（README/設計書の「`-v`付き停止禁止」ルールが該当）。
- クライアント向け一括セットアップスクリプトは現状Windows（`setup-client.bat`）のみ。
  macOS/Linuxは手動対応。
