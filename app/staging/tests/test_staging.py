"""staging.sh が、検証環境だけを操作し、確認に通らない設定では起動しないことのテスト。"""

from __future__ import annotations

import json
import subprocess

import pytest

PREFIX = "compose -p chiken-staging "


def test_start_uses_only_the_staging_project(staging):
    """本番を指す環境変数があっても、検証専用のプロジェクトだけを操作する。"""
    result = staging.run(
        "start",
        COMPOSE_PROJECT_NAME="app",
        COMPOSE_FILE="compose.yaml",
        COMPOSE_PROFILES="other",
        CHIKEN_DATA_DIR="/srv/production",
        CHIKEN_STAGING_DIR="/srv/production",
    )
    assert result.returncode == 0, result.stderr
    assert len(staging.started()) == 1
    assert staging.started()[0].endswith("up -d --build --wait qdrant api embedding reranker llm")
    compose_calls = [c for c in staging.calls() if c.startswith("compose ") and "version" not in c]
    assert compose_calls and all(c.startswith(PREFIX) for c in compose_calls)


@pytest.mark.parametrize(
    "args",
    [["stop"], ["stop", "llm"], ["status"], ["delete", "--yes"]],
)
def test_other_commands_use_only_the_staging_project(staging, args):
    # 設定ファイルが壊れていても止められるよう、Composeファイルも設定ファイルも要らない。
    staging.env_file.unlink()
    volumes = "chiken-staging_qdrant-data chiken-staging_llm-model-cache"
    result = staging.run(*args, COMPOSE_PROJECT_NAME="app", FAKE_VOLUMES=volumes)
    assert result.returncode == 0, result.stderr
    for call in staging.calls():
        if call.startswith("compose ") and "version" not in call:
            assert call.startswith(PREFIX)
        if call.startswith("volume ls"):
            assert call.endswith("label=com.docker.compose.project=chiken-staging")
    removed = [c for c in staging.calls() if c.startswith("volume rm")]
    assert removed == ([f"volume rm {v}" for v in volumes.split()] if "delete" in args else [])


def test_compose_option_beats_the_environment_variable(staging):
    """`-p` が COMPOSE_PROJECT_NAME より優先されることを、本物のComposeで確かめる。"""
    config = resolve(staging, COMPOSE_PROJECT_NAME="app")
    assert config["name"] == "chiken-staging"
    assert {v["name"] for v in config["volumes"].values()} == {
        "chiken-staging_qdrant-data",
        "chiken-staging_embedding-model-cache",
        "chiken-staging_llm-model-cache",
        "chiken-staging_reranker-model-cache",
    }
    assert [n["name"] for n in config["networks"].values()] == ["chiken-staging_default"]


def resolve(staging, files=("compose.staging.yaml",), **env):
    command = [*staging.compose, "-p", "chiken-staging", "--project-directory", "."]
    for name in files:
        command += ["-f", name]
    command += ["--env-file", "config/staging.env", "--profile", "tools"]
    result = subprocess.run(
        [*command, "config", "--format", "json"],
        cwd=staging.app,
        env={**staging.env, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_images_and_commands_are_inherited_from_production(staging):
    (staging.app / "config" / "docker.env").write_text("QDRANT_API_KEY=x\n", encoding="utf-8")
    (staging.app / "config" / "authentik.env").write_text("X=x\n", encoding="utf-8")
    production = resolve(staging, files=("compose.yaml",))["services"]
    services = resolve(staging)["services"]
    assert set(services) == {"qdrant", "indexer", "api", "eval", "embedding", "reranker", "llm"}
    for name, service in services.items():
        for key in ("image", "command", "deploy", "healthcheck", "build"):
            assert service.get(key) == production[name].get(key), (name, key)
        assert service.get("restart", "no") == "no"
        assert service["memswap_limit"] == service["mem_limit"]


SERVICE = "  qdrant:\n    extends:"
UNSAFE_COMPOSE = {
    "ポートの公開": (SERVICE, '  qdrant:\n    ports: ["6333:6333"]\n    extends:', "ポートを公開"),
    "本番のVolume": ("  qdrant-data:\n", "  qdrant-data:\n    name: app_qdrant-data\n", "app_qdr"),
    "外部のVolume": (
        "  qdrant-data:\n",
        "  qdrant-data:\n    external: true\n    name: chiken-staging_x\n",
        "検証専用ではありません",
    ),
    "本番のネットワーク": (
        "\nvolumes:\n  qdrant-data:",
        "\nnetworks:\n  default:\n    name: app_default\n    external: true\n"
        "\nvolumes:\n  qdrant-data:",
        "app_default",
    ),
    "ホストのネットワーク": (
        "  embedding:\n    extends:",
        "  embedding:\n    network_mode: host\n    extends:",
        "network_mode",
    ),
    "含めないサービス": (
        "services:\n",
        "services:\n  redis:\n    image: redis\n    mem_limit: 1g\n",
        "redis",
    ),
    "保存先の外のフォルダ": (
        "${CHIKEN_STAGING_DIR:?}/results",
        "./eval/results",
        "外のフォルダ",
    ),
    "メモリの上限なし": ("    mem_limit: 1g\n    memswap_limit: 1g\n", "", "mem_limit"),
    "cache-ramなし": ('      LLAMA_ARG_CACHE_RAM: "0"\n', "      URL: x\n", "--cache-ram"),
}


@pytest.mark.parametrize("case", UNSAFE_COMPOSE)
def test_unsafe_compose_is_not_started(staging, case):
    old, new, message = UNSAFE_COMPOSE[case]
    staging.edit("compose.staging.yaml", old, new)
    assert_not_started(staging, staging.run("start"), message)


def test_production_env_file_is_rejected(staging):
    """本番の設定ファイルを読む構成は、そのファイルがどこにあっても起動しない。"""
    production = staging.data.parent / "production.env"
    production.write_text("SECRET_KEY=x\nQDRANT_API_KEY=x\n", encoding="utf-8")
    staging.edit(
        "compose.staging.yaml",
        "[./config/staging.env]",
        f'["{production.as_posix()}", ./config/staging.env]',
    )
    assert_not_started(staging, staging.run("start"), "SECRET_KEY")


@pytest.mark.parametrize("name", ["docker.env", "authentik.env"])
def test_production_checkout_is_rejected(staging, name):
    (staging.app / "config" / name).write_text("X=x\n", encoding="utf-8")
    assert_not_started(staging, staging.run("start"), f"app/config/{name}")


@pytest.mark.parametrize(
    "line",
    ["CHIKEN_DATA_DIR=/srv/chiken/data", "COMPOSE_PROJECT_NAME=app", "POSTGRES_PASSWORD=x"],
)
def test_production_settings_are_rejected(staging, line):
    with staging.env_file.open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"{line}\n")
    assert_not_started(staging, staging.run("start"), line.split("=")[0])


@pytest.mark.parametrize("target", ["repo", "production", "production_parent", "missing"])
def test_wrong_staging_dir_is_rejected(staging, target):
    directory, env = staging.data, {}
    if target == "repo":
        directory = staging.app / "data"
    elif target == "production":
        env = {"CHIKEN_DATA_DIR": staging.data.parent.as_posix()}
    elif target == "production_parent":
        env = {"CHIKEN_DATA_DIR": (staging.data / "documents").as_posix()}
    else:
        directory = staging.data / "missing"
    path = f"config/{staging.env_file.name}"
    staging.edit(path, staging.data.as_posix(), directory.as_posix())
    message = {"repo": "リポジトリの外", "missing": "フォルダがありません"}
    assert_not_started(staging, staging.run("start", **env), message.get(target, "本番の保存先"))


def test_missing_env_file_is_rejected(staging):
    staging.env_file.unlink()
    assert_not_started(staging, staging.run("start"), "staging.env がありません")


def assert_not_started(staging, result, message):
    assert result.returncode != 0
    assert message in result.stderr
    assert staging.started() == []


# --- 空きの確認と、推論サービスの選択 ---


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_GPU": "12747"}, "GPUメモリの空きが足りません"),
        ({"FAKE_GPU": "20000 5000"}, "GPUメモリの空きが足りません"),
        ({"FAKE_GPU": ""}, "GPUメモリの空きを調べられません"),
        ({"FAKE_MEMORY": "10751"}, "メモリの空きが足りません"),
        ({"FAKE_MEMORY": ""}, "メモリの空きを調べられません"),
        ({"FAKE_DISK": "51199"}, "ディスクの空きが足りません"),
    ],
)
def test_start_requires_free_resources(staging, env, message):
    assert_not_started(staging, staging.run("start", **env), message)


def test_start_at_the_exact_threshold(staging):
    limits = {"FAKE_GPU": "12748", "FAKE_MEMORY": "10752", "FAKE_DISK": "51200"}
    assert staging.run("start", **limits).returncode == 0


@pytest.mark.parametrize(
    ("inference", "expected"),
    [
        ("none", "qdrant api"),
        ("llm", "qdrant api llm"),
        ("reranker,llm", "qdrant api reranker llm"),
    ],
)
def test_inference_services_can_be_selected(staging, inference, expected):
    # GPUを使わないなら、GPUがなくても起動できる。
    gpu = "" if inference == "none" else "11248"
    result = staging.run("start", "--inference", inference, FAKE_GPU=gpu)
    assert result.returncode == 0, result.stderr
    assert staging.started()[0].endswith(f"--wait {expected}")


@pytest.mark.parametrize("inference", ["ollama", ""])
def test_unknown_inference_is_rejected(staging, inference):
    result = staging.run("start", "--inference", inference)
    assert_not_started(staging, result, "推論サービス")


def test_running_services_are_not_counted_twice(staging):
    running = "qdrant api embedding reranker llm"
    result = staging.run("start", FAKE_RUNNING=running, FAKE_GPU="2048", FAKE_MEMORY="1024")
    assert result.returncode == 0, result.stderr


def test_check_does_not_start_anything(staging):
    assert staging.run("check").returncode == 0
    assert staging.started() == []


def test_failed_start_is_reported(staging):
    assert staging.run("start", FAKE_UP_STATUS="1").returncode != 0


# --- 索引作り・評価・削除・準備 ---


def test_index_reads_the_documents_file(staging):
    (staging.data / "documents" / "v1.json").write_text("{}", encoding="utf-8")
    assert_not_started(staging, staging.run("index", "v1.json", FAKE_RUNNING="qdrant"), "#143")

    (staging.app / "indexer" / "chiken_indexer" / "document_file.py").touch()
    assert_not_started(staging, staging.run("index", "v1.json"), "qdrant が動いていません")
    assert_not_started(staging, staging.run("index", "none.json"), "ファイルがありません")
    result = staging.run("index", "v1.json", FAKE_RUNNING="qdrant")
    assert result.returncode == 0, result.stderr
    assert staging.started()[0].endswith(
        "run --rm --build --no-deps indexer "
        "python -m chiken_indexer.main --documents-file /app/documents/v1.json"
    )


def test_eval_passes_options(staging):
    (staging.data / "questions" / "q.yaml").write_text("cases: []", encoding="utf-8")
    assert_not_started(staging, staging.run("eval", "../q.yaml"), "ファイル名")
    result = staging.run("eval", "q.yaml", "--label", "変更前 1", FAKE_RUNNING="api")
    assert result.returncode == 0, result.stderr
    assert staging.started()[0].endswith("eval /app/questions/q.yaml --label 変更前 1")


@pytest.mark.parametrize(
    ("args", "volumes"),
    [([], "chiken-staging_qdrant-data"), (["--yes"], "chiken-staging_x app_qdrant-data")],
)
def test_delete_stops_without_confirmation_or_with_foreign_volumes(staging, args, volumes):
    assert staging.run("delete", *args, FAKE_VOLUMES=volumes).returncode != 0
    assert not [c for c in staging.calls() if " down" in c or "volume rm" in c]


def test_setup_generates_separate_secrets(staging):
    staging.env_file.unlink()
    directory = staging.data.parent / "new"
    # Git Bashでは、/ で始まる形に直す。
    path = subprocess.run(
        [staging.bash, "-c", 'mkdir -p "$1" && cd "$1" && pwd', "-", str(directory)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()
    assert staging.run("setup", path).returncode == 0
    text = staging.env_file.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "=" in line and not line.startswith("#")]
    values = dict(line.split("=", 1) for line in lines)
    assert values["CHIKEN_STAGING_DIR"] == path
    assert values["QDRANT_API_KEY"] == values["QDRANT__SERVICE__API_KEY"]
    assert len({values["QDRANT_API_KEY"], values["LLAMA_API_KEY"]}) == 2
    assert all(len(values[k]) == 64 for k in ("QDRANT_API_KEY", "LLAMA_API_KEY"))
    assert {p.name for p in directory.iterdir()} == {"documents", "questions", "results"}
    assert [p.name for p in staging.env_file.parent.glob(".env*")] == []

    assert staging.run("setup", path).returncode == 0
    assert staging.env_file.read_text(encoding="utf-8") == text
