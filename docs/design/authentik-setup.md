# Authentikセットアップ手順（Outline OIDC連携）

Issue #21で追加したAuthentikコンテナは、起動しただけではOutlineと連携しません。
以下の手順を初回のみ手動で行う必要があります（Authentik管理UI上の操作のため、compose.yamlだけでは自動化できません）。

前提: 環境変数ファイルを用意した上で全コンテナが起動していること。`./app/scripts/start.sh`
（内部で環境変数ファイルの生成と `docker compose up -d` を行う）を実行すればよい。詳細は
[起動・停止スクリプトの使い方](scripts-usage.md) を参照。

`docker.env`（Outline/Outline用PostgreSQL/Redis）と `authentik.env`（Authentik/Authentik専用PostgreSQL）は別ファイルになっている。
両方とも `POSTGRES_DB` 等、公式postgresイメージが要求する同じ変数名を別の値で使う必要があるため、
1ファイルに統合すると値が衝突してしまう（Compose自体は `docker.env` を変数展開の対象として読み込まないため、
`${AUTHENTIK_PG_PASS}` のような書き方はcompose.yaml内では機能しない）。`setup.sh` がそれぞれのファイルに
対応する値を自動生成して記入する。

## 1. Authentik初回セットアップ

前提: Reverse Proxy（Issue #14）導入済みで、`auth.lab.local` / `knowledge.lab.local` が名前解決できること（`docs/design/reverse-proxy-setup.md` 参照）。

1. `https://auth.lab.local/` にアクセスする（初回は自動的にセットアップ画面へリダイレクトされる。`/if/flow/initial-setup/` への直接アクセスは、セッション未初期化のため拒否されることがある）。
2. 管理者（`akadmin`）のメールアドレス・パスワードを設定する。
   - メールアドレスは実在しなくてもよい（外部への送信は発生しない）。
3. 管理画面（`https://auth.lab.local/if/admin/`）にログインできることを確認する。

## 2. Outline用 OIDC Provider / Application の作成

1. 管理画面 → **Applications > Providers > Create** を開く。
2. Provider種別に **OAuth2/OpenID Provider** を選択する。
3. 主要項目を以下の通り設定する。
   - **Name**: `outline`
   - **Authorization flow**: `default-provider-authorization-implicit-consent` を選択する。
     （OutlineはAuthentikと同じ研究室が運営する内部アプリのため、同意画面を挟まない
     implicit-consentが適切。外部の信頼できないアプリを連携する場合は
     explicit-consent（同意画面あり）を使う。）
   - **Client type**: `Confidential`
   - **Redirect URIs**: `https://knowledge.lab.local/auth/oidc.callback`
   - **Scopes**: `openid`, `email`, `profile` を含める。
   - HTTPS化（Issue #26）前に `http://` でProviderを作成済みの場合は、この値を `https://` へ
     更新すること（更新しないとOutlineからのログイン後リダイレクトが失敗する）。
4. 保存後に発行される **Client ID** / **Client Secret** を控える。
5. **Applications > Applications > Create** で以下を設定する。
   - **Name**: `Outline`
   - **Slug**: `outline`
   - **Provider**: 手順3で作成したProviderを紐付ける。

## 3. Outline側の設定反映

`app/config/docker.env`（Git管理対象外）に、手順2で控えた値を設定する。

```
OIDC_CLIENT_ID=<発行されたClient ID>
OIDC_CLIENT_SECRET=<発行されたClient Secret>
```

その他の `OIDC_*` 項目は `docker.env.example` の値をそのまま使用してよい。設定後、リポジトリの一番上のフォルダで次を実行し、
Outlineコンテナを作り直す（`docker compose up` を直接使わない理由は [scripts-usage.md](scripts-usage.md) の7節）。

```bash
bash -c 'source ./app/scripts/lib.sh && compose up -d --force-recreate outline'
```

`https://knowledge.lab.local` を開き、ログイン画面に「Authentikでログイン」ボタンが表示されることを確認する。

## 4. 研究室メンバーのセルフ登録

セルフ登録フロー「研究室メンバー登録」（slug: `chiken-invite-enrollment`）は、
`app/authentik/blueprints/enrollment-invite-name-password.yaml` により**自動構築済み**（Prompt(氏名/パスワード/パスワード確認) → User write → User login）。
入力項目は氏名とパスワード（2回）のみで、メールアドレスは収集しない。ログインIDは入力された氏名をそのまま使う（重複時のみ連番を付与、`app/authentik/blueprints/enrollment-invite-name-password.yaml` 内のExpression Policyで自動生成）。

招待リンクは不要（Issue #104）。Authentikのログイン画面（`https://auth.lab.local/`）に表示される「新規登録」リンクから、誰でも登録できる。
管理画面での作業は無い。新メンバーには、端末の準備（証明書の信頼登録と hosts 設定）が済んだら、ログイン画面から登録するよう伝えればよい。

auth.lab.local は研究室LAN内（証明書・hosts 設定済みの端末）からしか到達できないため、誰でも登録できても外部から登録される心配はない。
slug に `invite` が残っているのは、既存サーバのFlowをそのまま使い続けるため（以前は招待リンク必須だった名残）。

### 動作確認

- ログイン画面に「新規登録」リンクが表示され、そこから氏名・パスワード（2回）のみでアカウントが作成できること。
- 作成直後にOutlineへリダイレクトされ、初回アクセス時にOutline側アカウントが自動作成されること（JITプロビジョニング）。
- 同じ氏名で2人目が登録した場合、ログインIDに連番が付与され、1人目のアカウントと衝突しないこと。

### 既存サーバでの切り替え（招待リンク制から移行する場合）

以前の招待リンク発行ページ（Issue #81, `/invite/`）は削除した。既存サーバでは以下を行う。

1. `config/docker.env` と `config/authentik.env` の `CHIKEN_INVITE_API_TOKEN`、`docker.env` の
   `AUTHENTIK_INTERNAL_URL` / `AUTHENTIK_PUBLIC_URL` を削除する（残っていても動作に影響はない）。
2. リポジトリの一番上のフォルダでコンテナを作り直し、Caddyfile と api の変更を反映する。

   ```bash
   bash -c 'source ./app/scripts/lib.sh && compose up -d --build --force-recreate api caddy'
   ```

3. Blueprint を適用する。Authentik はファイルが変わったときしか再適用しないため、`app` フォルダで手動でも実行しておく（何度実行してもよい）。
   - `enrollment-invite-name-password.yaml`: 招待リンク必須のステージを削除し、ログイン画面に「新規登録」リンクを付ける
   - `invite-admin.yaml`: 発行ページ用のサービスアカウント・トークン・Role・Application・Proxy Provider を削除し、組み込みOutpostの紐付けを空にする

   ```bash
   docker compose exec authentik-worker ak apply_blueprint custom/enrollment-invite-name-password.yaml
   docker compose exec authentik-worker ak apply_blueprint custom/invite-admin.yaml
   ```

4. 発行済みの招待リンクは、管理画面 **Directory > Invitations** から削除しておく（使われても登録できるだけなので、残っていても害はない）。

### Blueprintの再適用

`app/authentik/blueprints/` 配下のYAMLは、コンテナ起動時およびファイル変更検知時に自動適用される。
即座に反映させたい場合は以下でも実行できる。

```
docker exec app-authentik-server-1 ak apply_blueprint /blueprints/custom/<ファイル名>.yaml
```

## 5. Secret管理の確認

- `app/config/docker.env` と `app/config/authentik.env` がいずれもGit管理対象外（`.gitignore`）であることを確認する。
- `AUTHENTIK_SECRET_KEY` / `POSTGRES_PASSWORD`（authentik.env側） / `OIDC_CLIENT_SECRET` がリポジトリやコミット履歴に含まれていないことを確認する。
