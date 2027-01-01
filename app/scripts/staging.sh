#!/usr/bin/env bash
# 検証環境（ステージング）の準備・起動・停止・状態の確認（Issue #144）。
# 本番の start.sh / stop.sh / setup.sh とは別に動き、プロジェクト名は `-p chiken-staging` に固定する。
set -euo pipefail

# 環境変数で対象や設定が変わらないよう、先に消す。本番の保存先だけは、重なりの確認に使うため控えておく。
production_data_dir="${CHIKEN_DATA_DIR:-}"
unset "${!COMPOSE_@}" "${!CHIKEN_@}" STAGING_CODE

# shellcheck source=./lib.sh
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &>/dev/null && pwd)/lib.sh"

readonly PROJECT="chiken-staging"
REPO_DIR="$(dirname "$APP_DIR")"
ENV_FILE="$CONFIG_DIR/staging.env"

usage() {
  cat <<'USAGE'
使い方: staging.sh <コマンド>

  setup <保存先>        config/staging.env を作り（認証情報は自動生成）、保存先にフォルダを用意する
  check [推論]          起動前の確認だけを行う
  start [推論]          確認に通れば、qdrant・api と推論サービスを起動する
  stop                  すべて停止する（索引とモデルは残る）
  stop <サービス>...    指定したサービスだけを停止する
  status                コンテナ・メモリ・GPUメモリ・Volumeを表示する
  index <ファイル名>    <保存先>/documents/ の文書から索引を作る（Issue #143 が必要）
  eval <ファイル名> ... <保存先>/questions/ の質問集で評価する。続けて評価ツールの引数を渡せる
  delete [--yes]        検証環境のコンテナとVolume（索引・モデル）を削除する。保存先のファイルは残る

  [推論] は --inference embedding,reranker,llm の形で、起動するものだけを書く。
  省略すると3つとも、none なら1つも起動しない。
USAGE
}

# lib.sh の compose（本番用）を、検証専用のものに置き換える。本番を対象にする呼び出しを、このスクリプトに残さない。
# 設定ファイルが壊れていても停止・確認できるよう、動いているものの操作にはComposeファイルを渡さない。
compose() {
  docker compose -p "$PROJECT" "$@"
}

compose_with_config() {
  compose -f "$APP_DIR/compose.staging.yaml" --project-directory "$APP_DIR" \
    --env-file "$ENV_FILE" --profile tools "$@"
}

require_env_file() {
  [[ -f "$ENV_FILE" ]] || { log_error "$ENV_FILE がありません。先に staging.sh setup <保存先> を実行してください"; exit 1; }
}

staging_dir() {
  sed -n 's/^CHIKEN_STAGING_DIR=//p' "$ENV_FILE" | tail -n 1
}

# 空きを調べる関数。単位はMiB。調べられなければ空を返し、check.py が「調べられない」として止める。
gpu_free_mib() {
  # GPUが複数あるときは、どれが使われても足りるよう、一番少ないものを使う。
  nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | sort -n | head -n 1 || true
}
memory_available_mib() {
  LC_ALL=C free -m 2>/dev/null | awk '/^Mem:/ { print $7 }' || true
}
disk_free_mib() {
  local root
  root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" || return 0
  df -Pm "$root" 2>/dev/null | awk 'NR == 2 { print $4 }' || true
}

# preflight SERVICE...: 起動してよいかを調べ、問題があればここで終わる。
preflight() {
  require_cmd python3
  require_compose
  require_env_file
  local config running
  config="$(compose_with_config config --format json)" || { log_error "構成を読み込めないため、中止しました"; exit 1; }
  running="$(compose ps --services --status running)" || { log_error "動いているサービスを調べられないため、中止しました"; exit 1; }
  if ! python3 "$APP_DIR/staging/check.py" \
    --env-file "$ENV_FILE" --repo "$REPO_DIR" --production-data-dir "$production_data_dir" \
    --services "$*" --running "${running//$'\n'/ }" \
    --gpu-free "$(gpu_free_mib)" --memory-available "$(memory_available_mib)" \
    --disk-free "$(disk_free_mib)" <<<"$config"; then
    log_error "起動前の確認に通らなかったため、中止しました（何も起動していません）"
    exit 1
  fi
  log_info "起動前の確認に通りました: $*"
}

# --- 評価結果に残す実験条件（Issue #145） ---

# コードの版を `<コミット> clean|dirty` の形で返す。調べられなければ空か、コミットだけを返す。
code_version() {
  local commit changes
  commit="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null)" || return 0
  changes="$(git -C "$REPO_DIR" status --porcelain 2>/dev/null)" || { echo "$commit"; return 0; }
  if [[ -n "$changes" ]]; then echo "$commit dirty"; else echo "$commit clean"; fi
}

# 動いている推論サービスのモデルファイルのハッシュを、`<サービス> <sha256>  <パス>` の形で返す。
model_files() {
  local service running
  running="$(compose ps --services --status running)" || return 0
  for service in "$@"; do
    grep -qx "$service" <<<"$running" || continue
    compose exec -T "$service" sh -c \
      'find -L /root/.cache /data -type f \( -name "*.gguf" -o -name "*.safetensors" \) -exec sha256sum {} + 2>/dev/null' \
      </dev/null 2>/dev/null | sed "s/^/$service /" || true
  done
}

# 認証情報を含むため、画面やファイルに出さず、conditions.py にだけ渡す。
inspect_all() {
  local ids images
  ids="$(compose ps -q)" || ids=""
  if [[ -n "$ids" ]]; then
    # shellcheck disable=SC2086  # IDを1つずつ渡す
    docker inspect $ids || true
    # shellcheck disable=SC2086
    images="$(docker inspect --format '{{.Image}}' $ids | sort -u)" || images=""
    # shellcheck disable=SC2086
    [[ -z "$images" ]] || docker image inspect $images || true
  fi
  compose_with_config config --format json || true
}

# conditions COMMAND [MODEL_FILES] [ARG...]
conditions() {
  local command="$1" hashes="${2:-}" volume
  volume="$(docker volume inspect --format '{{.CreatedAt}}' "${PROJECT}_qdrant-data" 2>/dev/null)" || volume=""
  inspect_all 2>/dev/null | python3 "$APP_DIR/staging/conditions.py" "$command" \
    --indexes "$(staging_dir)/indexes" --code "$(code_version)" --volume "$volume" \
    --model-files "$hashes" "${@:3}"
}

# --- 評価中のGPUメモリの記録（Issue #146） ---

GPU_LOG=""
GPU_LOG_PID=""

# 記録を始め、GPU_LOG に記録ファイルの場所を入れる。GPUを調べられなければ、記録だけを省いて続ける。
# 評価用のコンテナにDockerの操作権限を渡さずに済むよう、ホスト側で調べる。
start_gpu_log() {
  local service ids="" id name containers=()
  if ! nvidia-smi >/dev/null 2>&1; then
    log_warn "GPUを調べられないため、GPUメモリの記録を省いて評価します"
    return 0
  fi
  ids="$(compose ps -q)" || ids=""
  if [[ -n "$ids" ]]; then
    # shellcheck disable=SC2086  # IDを1つずつ渡す
    ids="$(docker inspect --format '{{.Id}} {{index .Config.Labels "com.docker.compose.service"}}' $ids)" || ids=""
  fi
  while read -r id name; do
    for service in embedding reranker llm; do
      [[ "$name" != "$service" ]] || containers+=("$id=$name")
    done
  done <<<"$ids"
  # 評価用のコンテナから読めるよう、結果のフォルダに置く。評価が終わったら消す。
  GPU_LOG="$(mktemp "$(staging_dir)/results/.gpu.XXXXXX")" || {
    log_warn "GPUメモリの記録ファイルを作れないため、記録を省いて評価します"
    GPU_LOG=""
    return 0
  }
  trap stop_gpu_log EXIT
  python3 "$APP_DIR/staging/gpu.py" --output "$GPU_LOG" ${containers[@]+"${containers[@]}"} &
  GPU_LOG_PID=$!
  log_info "待機時のGPUメモリを記録しています（5秒）"
  sleep 5
}

stop_gpu_log() {
  if [[ -n "$GPU_LOG_PID" ]]; then
    kill "$GPU_LOG_PID" 2>/dev/null || true
    wait "$GPU_LOG_PID" 2>/dev/null || true
  fi
  [[ -z "$GPU_LOG" ]] || rm -f "$GPU_LOG"
}

require_running() {
  local running
  running="$(compose ps --services --status running)"
  grep -qx "$1" <<<"$running" || { log_error "$1 が動いていません。先に staging.sh start を実行してください"; exit 1; }
}

# 起動するサービスを SELECTED に入れる。
select_services() {
  SELECTED=(qdrant api)
  local inference="embedding,reranker,llm" name
  if (($# > 0)); then
    [[ "$1" == "--inference" && $# -eq 2 ]] || { log_error "不明な引数: $*"; usage; exit 1; }
    inference="$2"
  fi
  [[ "$inference" == "none" ]] && return 0
  for name in ${inference//,/ }; do
    case "$name" in
      embedding | reranker | llm) SELECTED+=("$name") ;;
      *) log_error "推論サービスではありません: $name（embedding, reranker, llm, none）"; exit 1 ;;
    esac
  done
  ((${#SELECTED[@]} > 2)) || { log_error "--inference に、起動する推論サービスを書いてください"; exit 1; }
}

cmd_setup() {
  local dir="${1:-}" partial key
  [[ $# -eq 1 && "$dir" == /* ]] || { log_error "保存先を絶対パスで1つ指定してください"; exit 1; }
  if [[ -f "$ENV_FILE" ]]; then
    log_info "既存のため変更しません: $ENV_FILE"
    return 0
  fi
  require_cmd openssl
  mkdir -p "$dir"/{documents,questions,results}
  # 認証情報が入るため、作った本人だけが読めるようにする。途中で失敗しても staging.env は残さない。
  partial="$(mktemp "$CONFIG_DIR/.env.staging.XXXXXX")"
  # shellcheck disable=SC2064  # partial はローカル変数なので、ここで展開する
  trap "rm -f '$partial'" EXIT
  cat "$ENV_FILE.example" >"$partial"
  inject_kv "$partial" CHIKEN_STAGING_DIR "$dir"
  key="$(openssl rand -hex 32)"
  inject_kv "$partial" QDRANT__SERVICE__API_KEY "$key"
  inject_kv "$partial" QDRANT_API_KEY "$key"
  key="$(openssl rand -hex 32)"
  inject_kv "$partial" LLAMA_API_KEY "$key"
  mv "$partial" "$ENV_FILE"
  log_info "作成しました: $ENV_FILE（保存先: $dir）"
}

cmd_start() {
  select_services "$@"
  preflight "${SELECTED[@]}"
  log_info "起動しています（初回はモデルのダウンロードに時間がかかります）: ${SELECTED[*]}"
  STAGING_CODE="$(code_version)"
  export STAGING_CODE
  # ブランチを切り替えた後に古いコードで評価しないよう、毎回イメージを作り直す。
  if ! compose_with_config up -d --build --wait "${SELECTED[@]}"; then
    compose ps -a
    log_error "起動を確認できませんでした。docker compose -p $PROJECT logs <サービス> で原因を調べ、不要なら staging.sh stop で止めてください"
    exit 1
  fi
  compose ps
}

cmd_stop() {
  require_compose
  if (($# > 0)); then
    compose stop "$@"
  else
    compose down --remove-orphans
  fi
  log_info "停止しました（索引とモデルは残っています）"
}

cmd_status() {
  require_compose
  compose ps -a
  local ids
  ids="$(compose ps -q)"
  if [[ -n "$ids" ]]; then
    # shellcheck disable=SC2086  # コンテナIDを1つずつ渡す
    docker stats --no-stream $ids
  fi
  docker volume ls --filter "label=com.docker.compose.project=$PROJECT"
  if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=name,memory.used,memory.free,memory.total --format=csv
    nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
  fi
  if command -v free >/dev/null 2>&1; then free -h; fi
}

# require_input SUBDIR NAME: 保存先のフォルダの直下にファイルがあるか。
require_input() {
  require_env_file
  [[ -n "$2" && "$2" != */* ]] || { log_error "$1/ の中のファイル名を指定してください"; exit 1; }
  [[ -f "$(staging_dir)/$1/$2" ]] || { log_error "ファイルがありません: $(staging_dir)/$1/$2"; exit 1; }
}

cmd_index() {
  [[ $# -eq 1 ]] || { log_error "文書のファイル名を1つ指定してください"; exit 1; }
  [[ -f "$APP_DIR/indexer/chiken_indexer/document_file.py" ]] || {
    log_error "この版のindexerは、書き出した文書を読めません（Issue #143 の変更が必要です）"
    exit 1
  }
  require_input documents "$1"
  preflight indexer
  require_running qdrant
  # 途中で失敗した索引を、前の条件のまま評価しないよう、先に「作成中」と記録する。
  conditions index-begin "$(model_files embedding)" --documents "$(staging_dir)/documents/$1" || {
    log_error "索引の条件を記録できないため、中止しました"
    exit 1
  }
  compose_with_config run --rm --build --no-deps indexer \
    python -m chiken_indexer.main --documents-file "/app/documents/$1"
  conditions index-done || log_warn "索引の条件を記録できませんでした。評価結果では「不明」になります"
}

cmd_eval() {
  require_input questions "${1:-}"
  preflight eval
  require_running api
  log_info "実験条件を調べています（モデルファイルのハッシュの計算に時間がかかります）"
  local found
  found="$(conditions eval "$(model_files embedding reranker llm)")" || {
    log_warn "実験条件を調べられませんでした。結果では「不明」になります"
    found="{}"
  }
  start_gpu_log
  compose_with_config run --rm --build --no-deps -e "CHIKEN_EVAL_CONDITIONS=$found" \
    -e "CHIKEN_EVAL_GPU_LOG=${GPU_LOG:+/app/results/${GPU_LOG##*/}}" \
    eval "/app/questions/$1" "${@:2}"
}

cmd_delete() {
  local assume_yes=false ans names name
  case "${1:-}" in
    "") ;;
    --yes) assume_yes=true ;;
    *) log_error "不明な引数: $1"; exit 1 ;;
  esac
  require_compose
  names="$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT")"
  for name in $names; do
    [[ "$name" == "${PROJECT}_"* ]] || { log_error "検証専用の名前ではないVolumeがあるため、中止しました: $name"; exit 1; }
  done
  log_warn "プロジェクト $PROJECT のコンテナと、次のVolumeを削除します（元に戻せません）: ${names//$'\n'/ }"
  if ! $assume_yes; then
    [[ -t 0 ]] || { log_error "非対話環境では --yes を指定してください"; exit 1; }
    read -r -p "削除しますか？ 'delete' と入力してください: " ans
    [[ "$ans" == "delete" ]] || { log_error "確認と一致しなかったため、中止しました"; exit 1; }
  fi
  compose down --remove-orphans
  for name in $names; do
    docker volume rm "$name"
  done
  log_info "削除しました。$ENV_FILE と、保存先の文書・質問集・結果は残っています"
}

main() {
  local command="${1:-}"
  (($# > 0)) && shift
  case "$command" in
    setup) cmd_setup "$@" ;;
    check) select_services "$@"; preflight "${SELECTED[@]}" ;;
    start) cmd_start "$@" ;;
    stop) cmd_stop "$@" ;;
    status) cmd_status ;;
    index) cmd_index "$@" ;;
    eval) cmd_eval "$@" ;;
    delete) cmd_delete "$@" ;;
    -h | --help) usage ;;
    *) usage >&2; exit 1 ;;
  esac
}

main "$@"
