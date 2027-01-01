"""検証環境を起動する前の確認（Issue #144）。app/scripts/staging.sh から呼ばれる。

`docker compose config --format json` の結果を標準入力から受け取り、本番と分かれているか、
空きが足りるかを調べる。問題が1つでもあれば、すべて表示して終了コード1で終わる。
サーバに追加のインストールをせずに済むよう、標準ライブラリだけを使う。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT = "chiken-staging"
SERVICES = {"qdrant", "indexer", "api", "eval", "embedding", "reranker", "llm"}
INFERENCE = ("embedding", "reranker", "llm")
LLAMA_CPP = ("reranker", "llm")
# compose.staging.yaml が、設定ファイルとは別にコンテナへ渡す環境変数。
COMPOSE_ENVIRONMENT = {"LLAMA_ARG_CACHE_RAM"}
# 手順書で本番の保存先としている場所（docs/design/data-dir-setup.md）。
PRODUCTION_DATA_DIR = "/srv/chiken/data"
PRODUCTION_CONFIGS = ("docker.env", "authentik.env")
# 検証環境では使わない項目。本番の設定ファイルをコピーすると、ここで見つかる。
FORBIDDEN_PREFIXES = ("COMPOSE_", "DOCKER_", "AUTHENTIK_", "OIDC_", "POSTGRES_")
FORBIDDEN_KEYS = {
    "CHIKEN_BACKUP_DIR",
    "CHIKEN_DATA_DIR",
    "DATABASE_URL",
    "OUTLINE_API_TOKEN",
    "SECRET_KEY",
    "UTILS_SECRET",
}
SECRETS = ("QDRANT__SERVICE__API_KEY", "QDRANT_API_KEY", "LLAMA_API_KEY")


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and not key.startswith("#"):
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            values[key] = value.strip().strip("\"'")
    return values


def _inside(path: str, parent: str) -> bool:
    path, parent = (os.path.normcase(os.path.realpath(p)) for p in (path, parent))
    try:
        return os.path.commonpath([path, parent]) == parent
    except ValueError:  # Windowsで、ドライブが違う
        return False


def check_env(env: dict[str, str]) -> list[str]:
    """設定ファイルに、本番用の項目やComposeの動作を変える項目がないか。"""
    problems = [
        f"staging.env に、検証環境で使わない項目があります: {key}"
        for key in sorted(env)
        if key in FORBIDDEN_KEYS or key.startswith(FORBIDDEN_PREFIXES)
    ]
    problems += [f"staging.env の {key} が空です" for key in SECRETS if not env.get(key)]
    return problems


def check_staging_dir(env: dict[str, str], repo: str, production_dirs: list[str]) -> list[str]:
    directory = env.get("CHIKEN_STAGING_DIR", "")
    if not os.path.isabs(directory):
        return ["CHIKEN_STAGING_DIR を絶対パスで指定してください"]
    problems = []
    if _inside(directory, repo):
        problems.append("CHIKEN_STAGING_DIR は、リポジトリの外にしてください")
    for production in production_dirs:
        if _inside(directory, production) or _inside(production, directory):
            problems.append(f"CHIKEN_STAGING_DIR が本番の保存先と重なっています: {production}")
    for name in ("documents", "questions", "results"):
        if not os.path.isdir(os.path.join(directory, name)):
            problems.append(f"フォルダがありません: {directory}/{name}")
    return problems


def check_repo(repo: str) -> list[str]:
    """本番の設定ファイルがある場所は、本番のフォルダとみなして使わない。"""
    return [
        f"本番用の設定ファイルがあります: app/config/{name}（本番とは別のフォルダにcloneする）"
        for name in PRODUCTION_CONFIGS
        if os.path.exists(os.path.join(repo, "app", "config", name))
    ]


def check_config(config: dict, env: dict[str, str]) -> list[str]:
    """Composeが解決した後の構成が、検証環境の中に閉じているか。"""
    problems = []
    if config.get("name") != PROJECT:
        problems.append(f"プロジェクト名が {PROJECT} ではありません: {config.get('name')}")
    for kind in ("volumes", "networks"):
        for key, value in (config.get(kind) or {}).items():
            name = (value or {}).get("name", "")
            if (value or {}).get("external") or not name.startswith(f"{PROJECT}_"):
                problems.append(f"{kind} の {key} が検証専用ではありません: {name}")

    services = config.get("services") or {}
    for name in sorted(set(services) - SERVICES):
        problems.append(f"検証環境に含めないサービスがあります: {name}")
    for name, service in sorted(services.items()):
        problems += [f"{name}: {p}" for p in _check_service(name, service, env)]
    return problems


def _check_service(name: str, service: dict, env: dict[str, str]) -> list[str]:
    problems = []
    if service.get("ports"):
        problems.append("ポートを公開しています")
    for key in ("network_mode", "container_name", "volumes_from", "external_links"):
        if service.get(key):
            problems.append(f"{key} は使えません")
    for volume in service.get("volumes") or []:
        source = volume.get("source") or ""
        if volume.get("type") == "bind" and not _inside(source, env.get("CHIKEN_STAGING_DIR", "")):
            problems.append(f"CHIKEN_STAGING_DIR の外のフォルダを使っています: {source}")
    environment = service.get("environment") or {}
    # Composeは env_file を展開して出力するため、別の設定ファイルを読んでいないかは項目名で調べる。
    for key in sorted(set(environment) - set(env) - COMPOSE_ENVIRONMENT):
        problems.append(f"staging.env にない環境変数が渡されています: {key}")
    if not int(service.get("mem_limit") or 0):
        problems.append("メモリの上限（mem_limit）がありません")
    if name in LLAMA_CPP and not (
        environment.get("LLAMA_ARG_CACHE_RAM") or "--cache-ram" in (service.get("command") or [])
    ):
        problems.append("--cache-ram（LLAMA_ARG_CACHE_RAM）の指定がありません")
    return problems


def check_resources(
    config: dict,
    env: dict[str, str],
    services: list[str],
    *,
    gpu_free: str,
    memory_available: str,
    disk_free: str,
) -> list[str]:
    """これから起動するサービスの分の空きがあるか。単位はMiB。調べられなければ起動しない。"""
    problems: list[str] = []

    def setting(key: str) -> int:
        try:
            value = int(env.get(key, ""))
        except ValueError:
            value = -1
        if value < 0:
            problems.append(f"staging.env の {key} を0以上の整数で指定してください")
            return 0
        return value

    def require(label: str, free: str, needed: int) -> None:
        try:
            available = int(free)
        except ValueError:
            problems.append(f"{label}の空きを調べられません")
            return
        if available < needed:
            problems.append(f"{label}の空きが足りません: 空き {available}MiB、必要 {needed}MiB")

    limits = (int(config["services"][s].get("mem_limit") or 0) // 1024**2 for s in services)
    memory = sum(limits)
    if services:
        needed = memory + setting("CHIKEN_STAGING_RESERVE_MEMORY_MIB")
        require("メモリ", memory_available, needed)
    inference = [s for s in INFERENCE if s in services]
    if inference:
        needed = sum(setting(f"CHIKEN_STAGING_GPU_MIB_{s.upper()}") for s in inference)
        require("GPUメモリ", gpu_free, needed + setting("CHIKEN_STAGING_RESERVE_GPU_MIB"))
    require("ディスク", disk_free, setting("CHIKEN_STAGING_MIN_DISK_MIB"))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="検証環境を起動する前の確認")
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--repo", required=True, help="リポジトリの一番上のフォルダ")
    parser.add_argument("--production-data-dir", default="", help="本番の CHIKEN_DATA_DIR")
    parser.add_argument("--services", required=True, help="起動するサービス（空白区切り）")
    parser.add_argument("--running", default="", help="既に動いているサービス（空白区切り）")
    parser.add_argument("--gpu-free", default="")
    parser.add_argument("--memory-available", default="")
    parser.add_argument("--disk-free", default="")
    args = parser.parse_args(argv)

    config = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    env = load_env(args.env_file)
    production_dirs = [d for d in (PRODUCTION_DATA_DIR, args.production_data_dir) if d]
    problems = [
        *check_repo(args.repo),
        *check_env(env),
        *check_staging_dir(env, args.repo, production_dirs),
        *check_config(config, env),
    ]
    missing = [s for s in args.services.split() if s not in (config.get("services") or {})]
    problems += [f"構成にないサービスです: {s}" for s in missing]
    if not missing:
        # 動いているサービスの分は、既に空きから引かれている。
        starting = [s for s in args.services.split() if s not in args.running.split()]
        problems += check_resources(
            config,
            env,
            starting,
            gpu_free=args.gpu_free,
            memory_available=args.memory_available,
            disk_free=args.disk_free,
        )
    for problem in problems:
        print(f"[確認NG] {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
