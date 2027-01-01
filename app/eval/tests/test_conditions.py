"""実験条件の保存と、前回の条件との比較（Issue #145）のテスト。"""

import copy
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
import respx

from chiken_eval.conditions import ENV_NAME, UNKNOWN, collect, compare_conditions, normalize
from chiken_eval.runner import main

SECRET = "s3cr3t-value"


def _service(model, **settings):
    return {
        "placement": "独立",
        "image": {"name": "image:1", "digest": "sha256:1"},
        "model": {
            "name": model,
            "revision": "未設定",
            "file": f"{model}.gguf",
            "sha256": f"hash-{model}",
            "quantization": "Q8_0",
        },
        "settings": settings,
        "unrecorded": [],
    }


def _conditions():
    code = {"commit": "c1", "dirty": False}
    return {
        "code": {"api": code, "indexer": code, "eval": code},
        "documents": {"sha256": "d1"},
        "index": {
            "collection": "chiken_staging",
            "chunks": 10,
            "chunk_size": "1000",
            "chunk_overlap": "100",
            "embedding": _service("e"),
        },
        "qdrant": {"name": "qdrant:1", "digest": "sha256:2"},
        "inference": {
            "embedding": _service("e"),
            "reranker": _service("r"),
            "llm": _service("l", **{"--ctx-size": "8192"}),
        },
        "settings": dict.fromkeys(normalize({})["settings"], "5"),
        "unrecorded_settings": [],
    }


@pytest.fixture
def evaluate(tmp_path, monkeypatch, capsys):
    """条件を渡して評価し、(保存した結果, 表示) を返す。"""
    questions = tmp_path / "questions.yaml"
    questions.write_text(
        'cases:\n  - query: "PCR"\n    expected_urls: ["https://x/doc/a"]\n', encoding="utf-8"
    )
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.test")
    monkeypatch.setenv("QDRANT_API_KEY", SECRET)
    monkeypatch.setenv("LLAMA_API_KEY", SECRET)

    def run(name, conditions=None, baseline=None, chunks=10):
        if conditions is None:
            monkeypatch.delenv(ENV_NAME, raising=False)
        else:
            monkeypatch.setenv(ENV_NAME, json.dumps(conditions))
        args = [str(questions), "--base-url", "http://api.test", "--output", str(tmp_path / name)]
        if baseline:
            args += ["--baseline", str(tmp_path / baseline)]
        with respx.mock:
            body = {"results": [{"url": "https://x/doc/a"}]}
            respx.get("http://api.test/search").respond(json=body)
            if conditions is not None:
                url = "http://qdrant.test/collections/chiken_staging/points/count"
                route = respx.post(url, headers={"api-key": SECRET})
                route.respond(json={"result": {"count": chunks}})
            assert main(args) == 0
        return (tmp_path / name).read_text(encoding="utf-8"), capsys.readouterr().out

    return run


def test_conditions_are_saved_without_secrets(evaluate):
    raw = _conditions() | {"QDRANT_API_KEY": SECRET}
    raw["settings"]["LLAMA_API_KEY"] = SECRET
    raw["inference"]["llm"]["env"] = [f"LLAMA_API_KEY={SECRET}"]
    text, out = evaluate("a.json", raw, chunks=42)
    saved = json.loads(text)["conditions"]
    expected = _conditions()
    expected["index"]["chunks"] = 42
    assert saved == expected
    assert SECRET not in text + out


def test_missing_conditions_are_unknown(evaluate):
    """staging.sh を通さない評価でも、項目を消さずに「不明」と残す。"""
    text, _ = evaluate("a.json")
    saved = json.loads(text)["conditions"]
    assert saved["documents"] == {"sha256": UNKNOWN}
    assert saved["code"]["api"] == {"commit": UNKNOWN, "dirty": UNKNOWN}
    assert saved["inference"]["llm"]["model"]["sha256"] == UNKNOWN
    assert saved["settings"]["RAG_TOP_K"] == UNKNOWN


def test_old_result_can_be_compared(evaluate, tmp_path):
    text, _ = evaluate("old.json", _conditions())
    old = json.loads(text)
    del old["conditions"]
    (tmp_path / "old.json").write_text(json.dumps(old), encoding="utf-8")
    _, out = evaluate("new.json", _conditions(), baseline="old.json")
    assert "前回の結果に実験条件がない" in out
    assert "検索: semantic: 比較1問" in out
    _, out = evaluate("newer.json", baseline="old.json")
    assert "前回と今回の結果に実験条件がない" in out


def test_same_conditions(evaluate):
    evaluate("a.json", _conditions())
    _, out = evaluate("b.json", _conditions(), baseline="a.json")
    assert "実験条件の違い: 0項目" in out
    assert "警告" not in out
    assert "確かめられない" not in out


def test_one_change_is_listed_without_a_warning(evaluate):
    after = _conditions()
    after["settings"]["RAG_TOP_K"] = "8"
    evaluate("a.json", _conditions())
    _, out = evaluate("b.json", after, baseline="a.json")
    assert "settings.RAG_TOP_K: 5 → 8" in out
    assert "警告" not in out


def test_two_changes_and_different_documents_are_warned(evaluate):
    after = _conditions()
    after["settings"]["RAG_TOP_K"] = "8"
    after["documents"]["sha256"] = "d2"
    evaluate("a.json", _conditions())
    _, out = evaluate("b.json", after, baseline="a.json")
    assert "警告: 条件が2つ以上違います（documents, settings.RAG_TOP_K）" in out
    assert "警告: 文書の版が前回と違います" in out


def test_unknown_documents_are_warned_but_not_counted(evaluate):
    after = _conditions()
    del after["documents"]
    evaluate("a.json", _conditions())
    _, out = evaluate("b.json", after, baseline="a.json")
    assert "文書の版が不明" in out
    assert "条件が2つ以上" not in out
    assert "同じか確かめられない条件: documents" in out


def _change(path, value):
    after = copy.deepcopy(_conditions())
    target = after
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return after


def test_changes_that_come_together_are_counted_once():
    # LLMのモデルを変えると、名前・ファイル・ハッシュが一緒に変わる。
    after = _change(["inference", "llm", "model"], _service("l2")["model"])
    diff = compare_conditions(_conditions(), after)
    assert len(diff.changed) == 3
    assert diff.factors == ["llm.model"]

    # Embeddingを変えると、新しい名前で索引を作り直す。
    after = _conditions()
    after["inference"]["embedding"] = after["index"]["embedding"] = _service("e2")
    after["index"] |= {"collection": "new", "chunks": 12}
    assert compare_conditions(_conditions(), after).factors == ["embedding.model"]

    after = _conditions()
    after["code"] = dict.fromkeys(after["code"], {"commit": "c2", "dirty": False})
    assert compare_conditions(_conditions(), after).factors == ["code"]


def test_settings_on_one_side_only():
    after = _change(["inference", "llm", "settings"], {"--ctx-size": "8192", "--parallel": "2"})
    diff = compare_conditions(_conditions(), after)
    assert diff.changed == [("inference.llm.settings.--parallel", "未設定", "2")]

    # 設定そのものが不明なら、違いとは数えない。
    for before in (_conditions(), _change(["inference", "llm", "settings"], {})):
        diff = compare_conditions(before, _change(["inference", "llm", "settings"], None))
        assert diff.changed == []
        assert diff.unknown_groups == ["llm.settings"]


@pytest.mark.parametrize(
    ("path", "value", "group"),
    [
        (["code", "api", "dirty"], True, "code"),
        (["inference", "llm", "unrecorded"], ["--api-key"], "llm.unrecorded"),
        (["unrecorded_settings"], ["RAG_NEW"], "unrecorded_settings"),
    ],
)
def test_same_marker_does_not_mean_same_condition(path, value, group):
    """未コミットの変更や、値を保存しない引数があるときは、同じとは言い切れない。"""
    both = _change(path, value)
    diff = compare_conditions(both, both)
    assert diff.changed == []
    assert diff.unknown_groups == [group]


@respx.mock
def test_embedding_precision_is_asked_to_the_server():
    raw = _conditions()
    del raw["inference"]["embedding"]["model"]["quantization"]
    environ = {
        ENV_NAME: json.dumps(raw),
        "QDRANT_URL": "http://qdrant.test",
        "EMBEDDING_URL": "http://embedding.test",
    }
    respx.post(url__startswith="http://qdrant.test").mock(side_effect=httpx.ConnectError("x"))
    info = respx.get("http://embedding.test/info").respond(json={"model_dtype": "float16"})
    found = collect(environ)
    assert found["inference"]["embedding"]["model"]["quantization"] == "float16"
    assert found["index"]["chunks"] == UNKNOWN

    info.respond(500)
    found = collect(environ)
    assert found["inference"]["embedding"]["model"]["quantization"] == UNKNOWN


@pytest.mark.parametrize("value", ["", "{", "[]", '"x"', '{"index": "x", "settings": null}'])
def test_broken_conditions_do_not_stop_the_evaluation(value):
    assert collect({ENV_NAME: value}) == normalize({})


def test_every_collected_item_is_saved(tmp_path):
    """staging.sh 側が集めた項目の名前が、保存する項目と合っている。"""
    path = Path(__file__).resolve().parents[2] / "staging" / "conditions.py"
    spec = importlib.util.spec_from_file_location("staging_conditions", path)
    staging = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(staging)

    def container(service, command=(), env=()):
        labels = {"com.docker.compose.service": service, "chiken.code": f"{'a' * 40} clean"}
        config = {"Image": "i:1@sha256:1", "Cmd": command, "Env": env, "Labels": labels}
        return {"State": {}, "Config": config}

    model = ["--hf-repo", "o/m", "--hf-file", "m-Q8_0.gguf", "--ctx-size", "1"]
    urls = [f"{key}=http://{name}" for name, key in staging.URL_KEYS.items()]
    rows = [container(name, model) for name in (*staging.INFERENCE, "qdrant")]
    rows.append(container("api", env=[*urls, "QDRANT_COLLECTION=c"]))
    files = {name: [("f" * 64, "/x/o_m_m-Q8_0.gguf")] for name in staging.INFERENCE}
    args = type("Args", (), {"indexes": tmp_path, "volume": "v"})
    code = {"commit": "a" * 40, "dirty": False}
    build = {"code": code, "chunk_size": "1", "chunk_overlap": "0"}
    inputs = staging.Inputs(json.dumps(rows))
    build["embedding"] = staging.inference_conditions(
        "embedding", "http://embedding", inputs, files["embedding"]
    )
    record = {"complete": True, "volume": "v", "documents_sha256": "d", "build": build}
    (tmp_path / "c.json").write_text(json.dumps(record), encoding="utf-8")

    raw = staging.eval_conditions(inputs, files, code, args)
    saved = normalize(raw)
    assert saved["index"].pop("chunks") == UNKNOWN  # 評価ツールが数える
    assert saved == raw
