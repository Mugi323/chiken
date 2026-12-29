# 新しい版への切り替えと、前の版への戻し方（Issue #121）

本番サーバを、新しいリリースブランチに切り替える手順。リリースブランチの決まりは
[README](../../README.md#リリースブランチの運用ルール) を参照。

以下では、今のブランチを `<今のブランチ>`、新しいリリースブランチを `<新しいブランチ>` と書く。
コマンドはリポジトリの一番上のフォルダで実行する。

## 0. 必ず守ること

- **サーバではコードを編集しない。** 画面・Caddyfile・AuthentikのBlueprintは、コンテナがこのフォルダから直接読む。
  編集やブランチの切り替えは、公開中の画面にそのまま影響する。
- **`docker compose` を直接使わず、下のコマンドを使う。** `CHIKEN_DATA_DIR` を設定したサーバで
  `docker compose up` を直接実行すると、別の保存先で起動し、Outlineが空に見える
  （[data-dir-setup.md](data-dir-setup.md)）。`app/scripts/lib.sh` の `compose` は、保存先の設定を自動で重ねる。
- ブランチを切り替えたら、続けて3節の最後まで進める。途中で止めると、画面だけが新しく、APIが古い状態になる。
- 切り替え中は使えない時間がある。利用者に知らせ、人の少ない時間に行う。
  `embedding` を作り直すときは、準備ができるまでCaddyも待つため、数分間はOutlineも開けない。
- コマンドは1行ずつ実行し、エラーが出たら次に進まない。

## 1. リリースブランチを作る（開発者のPC）

`main` のCIが成功していることを確かめてから作る。タグは、4節の確認が終わるまで打たない。

```bash
git fetch origin
git switch -c <新しいブランチ> --no-track origin/main
git push -u origin <新しいブランチ>
```

## 2. 切り替える前の確認（サーバ）

```bash
git status -sb
git log --oneline -1
git stash list
```

- 変更が残っていれば、先に進まない。必要な変更はブランチにコミットしてGitHubに上げる。
- 今のブランチ名とコミットを控える（戻すときに使う）。

バックアップを取り、最後に「バックアップ完了」と出ることを確かめる。

```bash
./app/scripts/backup.sh
```

新しい版で増えた設定と、イメージの版の変更を確かめる。

```bash
git fetch origin
git diff HEAD origin/<新しいブランチ> -- app/config/ app/compose.yaml
```

- `docker.env.example` や `authentik.env.example` に増えた項目があれば、`app/config/` の対応するファイルに書き足す
  （既存のファイルは自動では変わらない）。
- Outline・Authentik・PostgreSQLの版が変わる場合は、データベースの形式も変わることがある。
  そのときはブランチを戻すだけでは元に戻らず、バックアップからの復元が必要になる（5節）。

## 3. 切り替える（サーバ）

```bash
git switch <新しいブランチ>
bash -c 'source ./app/scripts/lib.sh && compose build api indexer'
./app/scripts/start.sh
bash -c 'source ./app/scripts/lib.sh && compose up -d --no-deps --force-recreate caddy authentik-server authentik-worker'
```

- `start.sh` はイメージを作り直さないため、先に `compose build` を実行する。
- `start.sh` が `embedding` の `Waiting` で止まって見えても、`Ctrl+C` を押さずに待つ（設定上は最大8分ほど）。
- 最後の1行は、CaddyfileとBlueprintの変更を読み込ませるために必要。

## 4. 確認する

- [ ] `bash -c 'source ./app/scripts/lib.sh && compose ps'` で、すべて `healthy` か `running` になっている
- [ ] `git status -sb` で、新しいブランチになっていて、変更が残っていない
- [ ] ログインでき、Outlineの文書と添付ファイルが以前と同じように見える
- [ ] 検索の結果が出て、原文のリンクが開く
- [ ] AI回答が出典付きで返る
- [ ] Pointsが表示される
- [ ] 検索の評価が前の版より悪くなっていない（[search-eval-setup.md](search-eval-setup.md)）

索引の作り方が変わった版では、全文書の索引が作り直される。終わるまで検索の結果が不完全になることがある。

問題がなければ、開発者のPCで、確認したコミットにタグを打つ。

```bash
git fetch origin
git tag -a v<番号> -m "v<番号>" origin/<新しいブランチ>
git push origin v<番号>
```

続けて、READMEの「リリースブランチ」の案内を新しいブランチに直す。

## 5. 前の版に戻す（サーバ）

確認で問題があり、すぐに直せないときは、3節と同じ手順で控えておいたブランチに戻す。

```bash
git switch <今のブランチ>
bash -c 'source ./app/scripts/lib.sh && compose build api indexer'
./app/scripts/start.sh
bash -c 'source ./app/scripts/lib.sh && compose up -d --no-deps --force-recreate caddy authentik-server authentik-worker'
```

- Outlineの文書とユーザーは、切り替えとは別の場所にあるため、そのまま残る。
- データベースの形式が変わっていて起動しないときは、[restore-guide.md](restore-guide.md) で復元する。
  バックアップの後に書かれた文書は失われる。
- 戻した後の問題は、開発者のPCで直し、PRを出してからやり直す。
- **`stop.sh --reset-data` と `docker compose down -v` は使わない。** データが消える。

## 確認の状況

- 2026-12-30に、本番サーバを `release/v2-points` へ切り替え、3節と4節を確認した。検索の評価は、質問集がまだないため行っていない。
- 5節（前の版に戻す手順）は、まだ実機で試していない。
