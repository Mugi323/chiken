#!/usr/bin/env bash
# backup.sh が、成功・失敗をポータル用のファイルに正しく記録するかを確かめる（Issue #137）。
# 実行: bash app/scripts/tests/backup.test.sh
# 一時フォルダにスクリプトを複製し、docker などを偽物に差し替えるため、本物のバックアップとコンテナには触らない。
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." &>/dev/null && pwd)"
ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT

mkdir -p "$ROOT/app/scripts" "$ROOT/app/portal" "$ROOT/app/config" "$ROOT/bin" "$ROOT/empty"
cp "$SOURCE_DIR/backup.sh" "$SOURCE_DIR/lib.sh" "$ROOT/app/scripts/"
echo 'PASSWORD=dummy-secret' >"$ROOT/app/config/docker.env"
STATUS="$ROOT/app/portal/backup-status.json"

cat >"$ROOT/bin/docker" <<'STUB'
#!/usr/bin/env bash
[[ "$*" == "compose version" ]] && exit 0
if [[ "$*" == *pg_dump* ]]; then
  [[ "${FAKE_FAIL:-}" == dump ]] && { echo "dummy-secret: connection failed" >&2; exit 1; }
  echo dump
else
  tar -C "$FAKE_EMPTY" -cf - .
fi
STUB
cat >"$ROOT/bin/rsync" <<'STUB'
#!/usr/bin/env bash
[[ "${FAKE_FAIL:-}" == rsync ]] && exit 1
cp -R "${@: -2:1}" "${@: -1}"
STUB
cat >"$ROOT/bin/flock" <<'STUB'
#!/usr/bin/env bash
[[ "${FAKE_FAIL:-}" != lock ]]
STUB
chmod +x "$ROOT"/bin/*

failed=0
check() { # check 説明 コマンド...
  local name="$1"
  shift
  if "$@"; then echo "ok - $name"; else
    echo "not ok - $name（記録: $(cat "$STATUS" 2>/dev/null || echo なし)）"
    failed=1
  fi
}

# run_backup FAIL [BACKUP_DIR]: 終了コードを RC に、出力を output.log に残す。
run_backup() {
  local dir="${2:-$(mktemp -d "$ROOT/backup.XXXXXX")}"
  RC=0
  PATH="$ROOT/bin:$PATH" FAKE_FAIL="$1" FAKE_EMPTY="$ROOT/empty" CHIKEN_BACKUP_DIR="$dir" \
    bash "$ROOT/app/scripts/backup.sh" >"$ROOT/output.log" 2>&1 || RC=$?
}
# ファイル全体が、決めた形（日時の数字だけ）と一致するか。パスなどが混ざれば失敗する。
# shellcheck disable=SC2329  # check から呼ばれる
status_is() { [[ "$(cat "$STATUS" 2>/dev/null)" =~ ^$1$ ]]; }
SUCCESS='\{"last_success": [0-9]+\}'
OLD='{"last_success": 1000}'
OLD_FAILED='\{"last_success": 1000, "last_failure": [0-9]+\}'

run_backup ""
check "成功すると終了コード0になる" test "$RC" -eq 0
check "成功すると、成功の日時だけを記録する" status_is "$SUCCESS"

rm -f "$STATUS"
run_backup dump
check "一度も成功していない状態の失敗を記録する" status_is '\{"last_success": null, "last_failure": [0-9]+\}'
run_backup dump
check "続けて失敗しても、記録の形が崩れない" status_is '\{"last_success": null, "last_failure": [0-9]+\}'

for cause in dump rsync; do
  echo "$OLD" >"$STATUS"
  run_backup "$cause"
  check "$cause の失敗で、0以外の終了コードになる" test "$RC" -ne 0
  check "$cause の失敗を記録し、最後の成功の日時を残す" status_is "$OLD_FAILED"
done

echo "$OLD" >"$STATUS"
run_backup "" "$ROOT/not-found"
check "保存先がないときも、失敗を記録する" status_is "$OLD_FAILED"

run_backup ""
check "次に成功すると、失敗の記録が消える" status_is "$SUCCESS"

echo "$OLD" >"$STATUS"
run_backup lock
check "別のバックアップの実行中は、終了コードが0以外になる" test "$RC" -ne 0
check "別のバックアップの実行中は、記録を変えない" status_is '\{"last_success": 1000\}'

bash "$ROOT/app/scripts/backup.sh" --help >/dev/null
check "--help は、記録を変えない" status_is '\{"last_success": 1000\}'

# 書き込み先をフォルダにして、記録だけを失敗させる。
mkdir "$STATUS.tmp"
run_backup ""
check "記録を書けなくても、バックアップは成功とする" test "$RC" -eq 0
check "記録を書けないときは、古い記録を残す" status_is '\{"last_success": 1000\}'

exit "$failed"
