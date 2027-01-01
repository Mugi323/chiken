"""評価結果に残す実験条件の集め方（Issue #145）のテスト。認証情報が混ざらないことも確かめる。"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

import conditions

APP = Path(__file__).resolve().parents[2]
SECRET = "s3cr3t-value"
DIGEST = f"sha256:{'d' * 64}"
LLM_HASH, OLD_HASH, EMBEDDING_HASH = "a" * 64, "b" * 64, "e" * 64
DOCUMENTS_HASH = "c" * 64
HUB = "/root/.cache/huggingface/hub"
LLM_FILE = f"{HUB}/models--Qwen--Qwen3-8B-GGUF/snapshots/1/Qwen3-8B-Q4_K_M.gguf"
EMBEDDING_FILE = "/data/models--Qwen--Qwen3-Embedding-0.6B/snapshots/1/model.safetensors"
LLM_COMMAND = ["--hf-repo", "Qwen/Qwen3-8B-GGUF", "--hf-file", "Qwen3-8B-Q4_K_M.gguf"]
SECRET_ENV = [f"{k}={SECRET}" for k in ("QDRANT_API_KEY", "LLAMA_API_KEY", "RAG_NEW_TOKEN")]


def container(service, image, command=(), env=(), labels=None):
    return {
        "Image": "image-id",
        "State": {"Running": True},
        "Config": {
            "Image": image,
            "Cmd": list(command),
            "Env": [*SECRET_ENV, *env],
            "Labels": {"com.docker.compose.service": service, **(labels or {})},
        },
    }


def containers(code="", api_env=()):
    llm = [*LLM_COMMAND, "--ctx-size", "8192", "-ngl", "99", "--port", "80", "--api-key", SECRET]
    urls = [f"{k}=http://{s}:80" for s, k in conditions.URL_KEYS.items()]
    env = [*urls, "QDRANT_COLLECTION=chiken_staging", "RAG_TOP_K=5", *api_env]
    return [
        container("qdrant", "qdrant/qdrant:v1.19.0"),
        container("api", "chiken-staging-api", env=env, labels={"chiken.code": code}),
        container(
            "embedding",
            f"tei:cuda@{DIGEST}",
            ["--model-id", "Qwen/Qwen3-Embedding-0.6B", "--auto-truncate"],
        ),
        container("llm", f"llama:server@{DIGEST}", llm, ["LLAMA_ARG_CACHE_RAM=2048"]),
    ]


IMAGES = [{"Id": "image-id", "RepoDigests": [f"qdrant/qdrant@{DIGEST}"]}]


@pytest.fixture
def lab(staging):
    """gitのリポジトリで、索引に使う文書と、動いているコンテナがある検証環境。"""
    root = staging.app.parent
    (root / ".gitignore").write_text("staging.env\n", encoding="utf-8")
    (staging.app / "indexer" / "chiken_indexer" / "document_file.py").touch()
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "x")
    staging.commit = git(root, "rev-parse", "HEAD")
    write(staging, "containers.json", containers(code=f"{staging.commit} clean"))
    write(staging, "images.json", IMAGES)
    models = f"{LLM_HASH}  {LLM_FILE}\n{EMBEDDING_HASH}  {EMBEDDING_FILE}\n"
    (root.parent / "models.txt").write_text(models, encoding="utf-8", newline="\n")
    documents = {"format": 1, "documents_sha256": DOCUMENTS_HASH, "documents": [{"text": "本文"}]}
    (staging.data / "documents" / "v1.json").write_text(json.dumps(documents), encoding="utf-8")
    (staging.data / "questions" / "q.yaml").write_text("cases: []", encoding="utf-8")
    staging.env |= {
        "FAKE_RUNNING": "qdrant api embedding llm",
        "FAKE_VOLUME_CREATED": "2027-01-01T00:00:00Z",
    }
    return staging


def git(root, *args):
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    command = ["git", "-C", str(root), *identity, "-c", "commit.gpgsign=false", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def write(staging, name, value):
    path = staging.app.parent.parent / name
    path.write_text(json.dumps(value), encoding="utf-8", newline="\n")


def evaluate(staging, **env):
    """評価ツールに渡した条件を返す。"""
    result = staging.run("eval", "q.yaml", "--label", "x", **env)
    assert result.returncode == 0, result.stderr
    [call] = [c for c in staging.calls() if " -e CHIKEN_EVAL_CONDITIONS=" in c][-1:]
    found = call.partition("CHIKEN_EVAL_CONDITIONS=")[2]
    passed, _, rest = found.partition(" -e CHIKEN_EVAL_GPU_LOG=")
    assert rest.endswith(" eval /app/questions/q.yaml --label x")
    return json.loads(passed)


def test_eval_receives_the_conditions(lab):
    indexed = lab.run("index", "v1.json")
    assert indexed.returncode == 0, indexed.stderr
    found = evaluate(lab)

    code = {"commit": lab.commit, "dirty": False}
    assert found["code"] == {"eval": code, "api": code, "indexer": code}
    assert found["documents"] == {"sha256": DOCUMENTS_HASH}
    index = found["index"]
    assert index["collection"] == "chiken_staging"
    assert (index["chunk_size"], index["chunk_overlap"]) == ("1000", "100")
    assert index["embedding"] == found["inference"]["embedding"]
    assert index["embedding"]["model"]["sha256"] == EMBEDDING_HASH
    assert found["qdrant"] == {"name": "qdrant/qdrant:v1.19.0", "digest": DIGEST}
    assert found["settings"]["RAG_TOP_K"] == "5"
    assert found["settings"]["LLM_MAX_TOKENS"] == "未設定"
    assert found["unrecorded_settings"] == ["RAG_NEW_TOKEN"]
    assert found["inference"]["reranker"] == {"placement": "独立（停止中）"}
    assert found["inference"]["llm"] == {
        "placement": "独立",
        "image": {"name": "llama:server", "digest": DIGEST},
        "model": {
            "name": "Qwen/Qwen3-8B-GGUF",
            "revision": "未設定",
            "file": "Qwen3-8B-Q4_K_M.gguf",
            "sha256": LLM_HASH,
            "quantization": "Q4_K_M",
        },
        "settings": {"--ctx-size": "8192", "--n-gpu-layers": "99", "LLAMA_ARG_CACHE_RAM": "2048"},
        "unrecorded": ["--api-key"],
    }


def test_secrets_are_not_recorded_or_shown(lab):
    """コンテナの環境変数・起動引数・staging.env の認証情報が、どこにも出ない。"""
    lab.edit("config/staging.env", "LLAMA_API_KEY=test-key", f"LLAMA_API_KEY={SECRET}")
    outputs = [lab.run("index", "v1.json"), lab.run("eval", "q.yaml")]
    written = [p.read_text(encoding="utf-8") for p in lab.data.rglob("*") if p.is_file()]
    shown = [o.stdout + o.stderr for o in outputs]
    assert all(o.returncode == 0 for o in outputs)
    assert (lab.data / "indexes" / "chiken_staging.json").exists()
    for text in (*written, *shown, *lab.calls()):
        assert SECRET not in text
        assert "test-key" not in text


def test_running_api_code_is_used_after_switching_branches(lab):
    """起動した後にコードを変えても、動いているapiの版を残す。"""
    (lab.app / "new.py").touch()
    found = evaluate(lab)
    assert found["code"]["eval"] == {"commit": lab.commit, "dirty": True}
    assert found["code"]["api"] == {"commit": lab.commit, "dirty": False}


def test_start_labels_the_api_with_the_code(lab):
    assert lab.run("start", STAGING_CODE="wrong").returncode == 0
    assert f"STAGING_CODE={lab.commit} clean" in lab.calls()
    command = [*lab.compose, "-p", "chiken-staging", "-f", "compose.staging.yaml"]
    command += ["--project-directory", ".", "--env-file", "config/staging.env"]
    result = subprocess.run(
        [*command, "config", "--format", "json"],
        cwd=lab.app,
        env={**lab.env, "STAGING_CODE": "abc clean"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert json.loads(result.stdout)["services"]["api"]["labels"] == {"chiken.code": "abc clean"}


@pytest.mark.parametrize("case", ["not_indexed", "failed", "volume_recreated", "no_volume"])
def test_index_conditions_are_dropped_when_not_certain(lab, case):
    if case == "failed":
        # 一度作った索引の更新に失敗したときも、前の記録を使わない。
        assert lab.run("index", "v1.json").returncode == 0
        assert lab.run("index", "v1.json", FAKE_RUN_STATUS="1").returncode != 0
    elif case != "not_indexed":
        assert lab.run("index", "v1.json").returncode == 0
    created = {"volume_recreated": "2027-02-01T00:00:00Z", "no_volume": ""}
    env = {"FAKE_VOLUME_CREATED": created[case]} if case in created else {}
    found = evaluate(lab, **env)
    assert found["index"] == {"collection": "chiken_staging"}
    assert "documents" not in found


def test_reusing_an_index_name_with_other_settings(lab):
    """同じ名前の索引には前の設定のチャンクが残るため、チャンクの設定を記録しない。"""
    lab.run("index", "v1.json")
    lab.edit("config/staging.env", "INDEXER_CHUNK_SIZE=1000", "INDEXER_CHUNK_SIZE=500")
    for _ in range(2):  # もう一度実行しても、混ざったことを忘れない。
        result = lab.run("index", "v1.json")
        assert result.returncode == 0
        assert "新しい名前" in result.stderr
    found = evaluate(lab)
    assert "chunk_size" not in found["index"]
    assert found["index"]["chunk_overlap"] == "100"
    assert found["documents"] == {"sha256": DOCUMENTS_HASH}


def test_eval_runs_even_if_nothing_can_be_collected(staging):
    """gitのリポジトリでなく、コンテナも調べられないとき。"""
    (staging.data / "questions" / "q.yaml").write_text("cases: []", encoding="utf-8")
    assert evaluate(staging, FAKE_RUNNING="api") == {"code": {"eval": {}}}


# --- 起動引数・モデル・接続先の読み取り ---


def service(command, files=()):
    return conditions.service_conditions({"Config": {"Cmd": list(command)}}, {}, list(files))


@pytest.mark.parametrize(
    ("command", "files", "expected"),
    [
        (LLM_COMMAND, [(LLM_HASH, LLM_FILE), (OLD_HASH, LLM_FILE.replace("Q4_K_M", "Q8_0"))], "a"),
        (LLM_COMMAND, [(LLM_HASH, "/root/.cache/Qwen_Qwen3-8B-GGUF_Qwen3-8B-Q4_K_M.gguf")], "a"),
        # 同じ名前で中身の違うファイルがあり、どちらを使っているか分からない。
        (LLM_COMMAND, [(LLM_HASH, LLM_FILE), (OLD_HASH, LLM_FILE.replace("/1/", "/2/"))], None),
        (["--model", "/m/x-Q8_0.gguf"], [(LLM_HASH, "/m/x-Q8_0.gguf")], "a"),
        (LLM_COMMAND, [(OLD_HASH, "/root/.cache/other.gguf")], None),
    ],
)
def test_model_file_is_matched_to_the_command(command, files, expected):
    found = service(command, files)["model"].get("sha256")
    assert found == (expected and expected * 64)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["--hf-repo", "ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF"], "Q8_0"),
        (["-hf", "org/model-GGUF:UD-IQ2_M"], "IQ2_M"),
        (["--model-id", "Qwen/Qwen3-Embedding-0.6B"], None),
    ],
)
def test_quantization_is_read_from_the_name(command, expected):
    assert service(command)["model"].get("quantization") == expected


def test_shared_inference_does_not_record_the_address():
    api = container("api", "api", env=["LLM_URL=http://user:pw@192.0.2.1:80"])
    inputs = conditions.Inputs(json.dumps([api]))
    args = type("Args", (), {"indexes": Path("none"), "volume": ""})
    found = conditions.eval_conditions(inputs, {}, {}, args)
    assert found["inference"]["llm"] == {"placement": "共用"}
    assert "192.0.2.1" not in json.dumps(found)


def test_settings_match_the_eval_tool_and_the_template():
    """設定を増やしたとき、保存するか、しないかを決め忘れない。"""
    source = (APP / "eval" / "chiken_eval" / "conditions.py").read_text(encoding="utf-8")
    values = {
        node.targets[0].id: node.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    assert ast.literal_eval(values["SETTINGS"]) == conditions.API_SETTINGS

    template = (APP / "config" / "staging.env.example").read_text(encoding="utf-8")
    keys = {line.partition("=")[0] for line in template.splitlines() if line[:1].isupper()}
    handled_separately = {
        "QDRANT__SERVICE__API_KEY",
        "QDRANT_API_KEY",
        "QDRANT_URL",
        "LLAMA_API_KEY",
        "URL",
        "QDRANT_COLLECTION",
        "INDEXER_CHUNK_SIZE",
        "INDEXER_CHUNK_OVERLAP",
        *conditions.URL_KEYS.values(),
    }
    remaining = {k for k in keys if not k.startswith("CHIKEN_STAGING_")} - handled_separately
    assert remaining == set(conditions.API_SETTINGS)
