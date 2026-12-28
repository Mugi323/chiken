#!/usr/bin/env bash
# 復元の練習: バックアップのDBダンプを一時的なコンテナへ復元し、件数を本番と見比べる（Issue #16）。
# 本番のコンテナ・データは読み取るだけで変更しない。一時コンテナは終了時に必ず削除する。
set -euo pipefail
# shellcheck source=./lib.sh
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &>/dev/null && pwd)/lib.sh"

usage() {
  cat <<'EOF'
使い方: restore-test.sh [スナップショットのディレクトリ] [-h|--help]

省略時は CHIKEN_BACKUP_DIR（config/docker.env または環境変数）の latest を使います。
本番のOutline・Authentikが起動している状態で実行してください（件数を比べるため）。
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

require_compose

if [[ -z "${CHIKEN_BACKUP_DIR:-}" && -f "$CONFIG_DIR/docker.env" ]]; then
  CHIKEN_BACKUP_DIR="$(sed -n 's/^CHIKEN_BACKUP_DIR=//p' "$CONFIG_DIR/docker.env" | tail -n 1)"
fi
SNAPSHOT="${1:-${CHIKEN_BACKUP_DIR:+$CHIKEN_BACKUP_DIR/latest}}"
[[ -n "$SNAPSHOT" ]] || { log_error "CHIKEN_BACKUP_DIR が未設定です。スナップショットを引数で指定してください"; exit 1; }
[[ -d "$SNAPSHOT" ]] || { log_error "スナップショットが見つかりません: $SNAPSHOT"; exit 1; }
SNAPSHOT="$(cd -- "$SNAPSHOT" && pwd -P)"
for f in outline-postgres.dump authentik-postgres.dump config/docker.env config/authentik.env; do
  [[ -s "$SNAPSHOT/$f" ]] || { log_error "バックアップに含まれていないか、空です: $f"; exit 1; }
done
[[ -d "$SNAPSHOT/outline-storage" ]] || { log_error "バックアップに含まれていません: outline-storage/"; exit 1; }
log_info "対象のスナップショット: $SNAPSHOT"

containers=()
cleanup() {
  ((${#containers[@]} == 0)) || docker rm -f -v "${containers[@]}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# restore_db SERVICE NAME DUMP: 本番のSERVICEと同じイメージで一時DBを起動し、DUMPを復元する。
restore_db() {
  local service="$1" name="$2" dump="$3" id image ready=false
  id="$(compose ps -q "$service")"
  [[ -n "$id" ]] || { log_error "本番の $service が起動していません"; exit 1; }
  image="$(docker inspect --format '{{.Config.Image}}' "$id")"
  log_info "復元しています: $(basename "$dump")（一時コンテナ $name, $image）"
  containers+=("$name")
  # 本番と接触しないよう、ネットワークにはつながない。
  docker run -d --name "$name" --network none \
    -e POSTGRES_USER=restore -e POSTGRES_PASSWORD=restore -e POSTGRES_DB=restore "$image" >/dev/null
  # 初期化中の仮サーバはTCPで待ち受けないため、127.0.0.1への接続で起動完了を判定する。
  for _ in $(seq 60); do
    if docker exec "$name" pg_isready -q -h 127.0.0.1 -U restore -d restore; then
      ready=true
      break
    fi
    sleep 1
  done
  $ready || { log_error "一時DBが起動しませんでした: $name"; exit 1; }
  docker exec -i "$name" pg_restore -U restore -d restore --no-owner --no-privileges --exit-on-error <"$dump"
}

failed=false
# report LABEL BACKUP PRODUCTION: 件数を並べて表示する。本番にあるのにバックアップが0件なら失敗とする。
report() {
  local mark="OK"
  if ((${2} == 0 && ${3} > 0)); then
    mark="NG"
    failed=true
  fi
  printf '  [%s] %s: バックアップ %s / 本番 %s\n' "$mark" "$1" "$2" "$3"
}

# compare_db LABEL SERVICE NAME SQL
compare_db() {
  local backup production
  backup="$(docker exec "$3" psql -U restore -d restore -tAc "$4")"
  # shellcheck disable=SC2016  # 変数はコンテナ内で展開する
  production="$(compose exec -T "$2" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "$1"' _ "$4" </dev/null)"
  report "$1" "$backup" "$production"
}

outline_db="chiken-restore-test-outline-$$"
authentik_db="chiken-restore-test-authentik-$$"
restore_db postgres "$outline_db" "$SNAPSHOT/outline-postgres.dump"
restore_db authentik-postgres "$authentik_db" "$SNAPSHOT/authentik-postgres.dump"

log_info "件数を比べます（バックアップ後に増減した分の差は正常です）"
compare_db "Outlineの文書" postgres "$outline_db" 'SELECT count(*) FROM documents WHERE "deletedAt" IS NULL'
compare_db "Outlineのコレクション" postgres "$outline_db" 'SELECT count(*) FROM collections WHERE "deletedAt" IS NULL'
compare_db "Outlineの利用者" postgres "$outline_db" 'SELECT count(*) FROM users'
compare_db "Authentikの利用者" authentik-postgres "$authentik_db" 'SELECT count(*) FROM authentik_core_user'
backup_files="$(find "$SNAPSHOT/outline-storage" -type f | wc -l)"
production_files="$(compose exec -T outline sh -c 'find /var/lib/outline/data -type f | wc -l' </dev/null)"
report "Outlineの添付ファイル" "$((backup_files))" "$((production_files))"

if $failed; then
  log_error "復元の練習に失敗しました。NG の項目を確認してください"
  exit 1
fi
log_info "復元の練習に成功しました（一時コンテナは削除します。本番は変更していません）"
