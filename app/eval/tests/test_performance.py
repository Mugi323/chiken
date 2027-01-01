"""応答時間とGPUメモリの集計・保存・比較（Issue #146）のテスト。"""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest
import respx

from chiken_eval.performance import (
    GPU_LOG_ENV,
    load_gpu_log,
    percentile,
    summarize_gpu,
    summarize_latency,
)
from chiken_eval.runner import main


def _rounds(*rounds):
    return [[{"total_ms": v} for v in values] for values in rounds]


# --- 応答時間の集計 ---


@pytest.mark.parametrize(
    ("count", "expected"), [(1, 1), (2, 2), (19, 19), (20, 19), (30, 29), (100, 95)]
)
def test_percentile_is_a_measured_value(count, expected):
    assert percentile(list(range(count, 0, -1)), 95) == expected


def test_summary_has_median_p95_max_and_count():
    summary = summarize_latency(_rounds([*range(1, 30), 1000]))["total_ms"]
    assert (summary["median"], summary["p95"], summary["max"]) == (15.5, 29, 1000)
    assert summary["count"] == 30
    # 1回だけでは、揺れは分からない。
    assert summary["round_medians"] == []
    assert summary["case_spread"] is None


def test_warmup_is_excluded_from_the_start_only():
    summary = summarize_latency(_rounds([9000, 8000, 10, 20], [30, 40, 50, 60]), warmup=2)
    assert summary["total_ms"]["count"] == 6
    assert summary["total_ms"]["max"] == 60


def test_warmup_can_cover_more_than_one_round():
    summary = summarize_latency(_rounds([9000, 8000], [7000, 20]), warmup=3)["total_ms"]
    assert (summary["count"], summary["max"]) == (1, 20)


def test_repeats_show_the_spread():
    summary = summarize_latency(_rounds([100, 200, 300], [110, 260, 290]))["total_ms"]
    assert summary["count"] == 6
    assert summary["round_medians"] == [200, 260]
    assert summary["case_spread"] == {"median": 10, "max": 60}


def test_round_medians_use_the_same_questions():
    """最初の1件を除いた質問は、2回目の中央値にも入れない。"""
    summary = summarize_latency(_rounds([9999, 20, 30], [1, 22, 32]), warmup=1)["total_ms"]
    assert summary["round_medians"] == [25, 27]
    assert summary["count"] == 5


def test_llm_time_excludes_questions_that_did_not_call_it():
    rounds = [[{"search_ms": 0, "llm_ms": 0}, {"search_ms": 10, "llm_ms": 2000}]]
    summary = summarize_latency(rounds)
    assert (summary["llm_ms"]["count"], summary["llm_ms"]["median"]) == (1, 2000)
    # 検索の0は、1ミリ秒より速かったという測定値。
    assert summary["search_ms"]["count"] == 2


def test_no_measurements():
    assert summarize_latency([]) == {}
    assert summarize_latency([[{}]]) == {}


# --- GPUメモリの集計 ---


def _sample(time, llm=6000, embedding=1000, other=500, utilization=10):
    values = [v for v in (llm, embedding, other) if v is not None]
    return {
        "time": time,
        "services": {"embedding": embedding, "llm": llm},
        "other": other,
        "used": sum(values),
        "capacity": 24576,
        "utilization": utilization,
    }


def test_gpu_idle_and_max():
    samples = [
        _sample(1, utilization=0),
        _sample(2, llm=6100, utilization=4),
        _sample(3, utilization=2),
        _sample(10, llm=6500, utilization=90),
        # サービスごとの最大は、同時とは限らない。
        _sample(11, embedding=1400, other=9000, utilization=100),
    ]
    gpu = summarize_gpu(samples, started=10)
    assert gpu["samples"] == {"idle": 3, "running": 2}
    assert gpu["services"]["llm"] == {"idle": 6000, "max": 6500}
    assert gpu["services"]["embedding"] == {"idle": 1000, "max": 1400}
    assert gpu["total"] == {"idle": 7000, "max": 7500}
    assert gpu["other"] == {"idle": 500, "max": 9000}
    assert gpu["device"] == {"idle": 7500, "max": 16400}
    assert gpu["device_capacity"] == 24576
    assert gpu["utilization"]["idle"] == {"median": 2, "max": 4}
    assert gpu["utilization"]["running"] == {"median": 95, "max": 100}


def test_unknown_gpu_memory_is_not_zero():
    samples = [_sample(1, llm=None, utilization=None), _sample(3, llm=None, utilization=None)]
    gpu = summarize_gpu(samples, started=2)
    assert gpu["services"]["llm"] == {"idle": None, "max": None}
    assert gpu["total"] == {"idle": None, "max": None}
    assert gpu["services"]["embedding"]["max"] == 1000
    assert gpu["utilization"] == {"idle": None, "running": None}


def test_gpu_log_with_a_partial_line(tmp_path):
    path = tmp_path / "gpu"
    path.write_text(json.dumps(_sample(1)) + '\n{"time": 2, "serv', encoding="utf-8")
    assert load_gpu_log(str(path), 5)["samples"] == {"idle": 1, "running": 0}


def test_gpu_log_matches_the_host_script(tmp_path, monkeypatch):
    """ホスト側（app/staging/gpu.py）が書く項目の名前が、集計する項目と合っている。"""
    path = Path(__file__).resolve().parents[2] / "staging" / "gpu.py"
    spec = importlib.util.spec_from_file_location("staging_gpu", path)
    gpu = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gpu)
    rows = {gpu.GPU_QUERY: [[7500, 24576, 30]], gpu.PROCESS_QUERY: [[1, 6000], [2, 1500]]}
    monkeypatch.setattr(gpu, "query", rows.__getitem__)
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "cgroup").write_text("0::/docker-abc.scope", encoding="utf-8")
    found = summarize_gpu([gpu.sample({"abc": "llm"}, tmp_path)], started=0)
    assert found["services"] == {"llm": {"idle": None, "max": 6000}}
    assert found["total"]["max"] == 6000
    assert found["other"]["max"] == 1500
    assert found["device"]["max"] == 7500
    assert found["utilization"]["running"] == {"median": 30, "max": 30}


# --- 評価の実行・保存・比較 ---

QUESTIONS = (
    'cases:\n  - query: "PCR"\n    expected_urls: ["https://x/doc/a"]\n'
    '  - query: "鍵"\n    expected_urls: ["https://x/doc/a"]\n'
    '  - query: "天気"\n    expected_urls: []\n'
)


@pytest.fixture
def evaluate(tmp_path, monkeypatch, capsys):
    """評価して、(保存した結果, 表示, 送った質問) を返す。"""
    questions = tmp_path / "questions.yaml"
    questions.write_text(QUESTIONS, encoding="utf-8")
    monkeypatch.delenv(GPU_LOG_ENV, raising=False)

    def run(name, *args, llm_ms=2000, baseline=None, gpu=None):
        sent = []
        if gpu is not None:
            path = tmp_path / "gpu.jsonl"
            path.write_text("".join(json.dumps(s) + "\n" for s in gpu), encoding="utf-8")
            monkeypatch.setenv(GPU_LOG_ENV, str(path))
        else:
            monkeypatch.delenv(GPU_LOG_ENV, raising=False)

        def search(request):
            sent.append((request.url.params["mode"], request.url.params["q"]))
            return httpx.Response(200, json={"results": [{"url": "https://x/doc/a"}]})

        def chat(request):
            question = json.loads(request.content)["question"]
            sent.append(("rag", question))
            timings = {"search_ms": 100, "rerank_ms": 200, "llm_ms": llm_ms + len(sent)}
            if question == "天気":
                body = {"abstained": True, "timings": timings | {"llm_ms": 0}}
            else:
                # 鍵は、2回目だけ正解を引用しない。
                cited = question != "鍵" or sent.count(("rag", "鍵")) == 1
                source = {"url": "https://x/doc/a", "cited": cited}
                body = {"answer": "a", "sources": [source], "timings": timings}
            return httpx.Response(200, json=body)

        argv = [str(questions), "--base-url", "http://api.test", "--output", str(tmp_path / name)]
        if baseline:
            argv += ["--baseline", str(tmp_path / baseline)]
        with respx.mock:
            respx.get("http://api.test/search").mock(side_effect=search)
            respx.post("http://api.test/chat").mock(side_effect=chat)
            assert main([*argv, *args]) == 0
        saved = json.loads((tmp_path / name).read_text(encoding="utf-8"))
        return saved, capsys.readouterr().out, sent

    return run


def test_times_are_saved_per_question_and_stage(evaluate):
    args = ["--mode", "semantic,hybrid", "--rag", "--repeat", "2", "--warmup", "1"]
    saved, out, sent = evaluate("a.json", *args)

    # 1件ずつ、質問セットごとに繰り返す。
    assert [q for m, q in sent if m == "hybrid"] == ["PCR", "鍵"] * 2
    assert [q for m, q in sent if m == "rag"] == ["PCR", "鍵", "天気"] * 2

    assert saved["measurement"] == {"repeat": 2, "warmup": 1}
    for mode in ("semantic", "hybrid"):
        cases = saved["search"][mode]["cases"]
        assert [len(c["elapsed_ms"]) for c in cases] == [2, 2]
        assert saved["latency"][f"search:{mode}"]["elapsed_ms"]["count"] == 3
    first = saved["rag"][0]
    assert [set(t) for t in first["timings"]] == [{"search_ms", "rerank_ms", "llm_ms"}] * 2
    assert first["total_ms"] == sum(first["timings"][0].values())
    counts = {stage: s["count"] for stage, s in saved["latency"]["rag"].items()}
    assert counts == {"search_ms": 5, "rerank_ms": 5, "llm_ms": 3, "total_ms": 5}
    assert "rag LLM: 中央値" in out
    assert "揺れ: 回ごとの中央値" in out


def test_changed_answers_are_reported(evaluate):
    saved, out, _ = evaluate("a.json", "--rag", "--repeat", "2")
    assert saved["rag"][1]["outcome"] == "引用OK"
    assert saved["rag"][1]["outcomes"] == ["引用OK", "未引用"]
    assert "判定が変わった質問: 1問" in out
    assert "引用OK / 未引用  鍵" in out


def test_search_time_is_measured_around_the_request(monkeypatch):
    from chiken_eval import runner
    from chiken_eval.metrics import EvalCase

    clock = [1.0]
    monkeypatch.setattr(runner.time, "perf_counter", lambda: clock[0])

    def search(_):
        clock[0] += 0.25
        return httpx.Response(200, json={"results": []})

    with respx.mock:
        respx.get("http://api.test/search").mock(side_effect=search)
        [result] = runner.run([EvalCase("q", ("u",))], "http://api.test", 5)
    assert result.elapsed_ms == 250


def test_evaluation_without_gpu(evaluate, monkeypatch):
    saved, out, _ = evaluate("a.json", "--rag")
    assert saved["gpu"] is None
    assert saved["latency"]["rag"]["total_ms"]["count"] == 3
    assert "[GPUメモリ] 記録なし" in out
    # 記録ファイルが空（GPUを調べられなかった）でも、評価は続ける。
    saved, _, _ = evaluate("b.json", "--rag", gpu=[])
    assert saved["gpu"] is None


def test_time_and_memory_changes_are_shown(evaluate):
    future = 10**11
    evaluate("a.json", "--rag", gpu=[_sample(1), _sample(future, llm=6500)])
    gpu = [_sample(1, llm=9000), _sample(future, llm=9600)]
    saved, out, _ = evaluate("b.json", "--rag", llm_ms=3000, baseline="a.json", gpu=gpu)
    assert saved["gpu"]["services"]["llm"] == {"idle": 9000, "max": 9600}
    assert "rag LLM: 中央値2004 → 3004（+1000）" in out
    assert "llm: 待機時6000 → 9000（+3000）, 最大6500 → 9600（+3100）" in out
    assert "検証環境の合計: 待機時7000 → 10000（+3000）" in out
    assert "測り方が違います" not in out

    _, out, _ = evaluate("c.json", "--rag", "--repeat", "2", baseline="b.json")
    assert "測り方が違います（繰り返し 1 → 2回" in out
    assert "GPUメモリ: 今回の記録がないため、比べません" in out


def test_old_result_can_be_compared(evaluate, tmp_path):
    """#146 より前の結果には、RAG回答の合計時間しかない。"""
    old, _, _ = evaluate("old.json", "--rag")
    for key in ("measurement", "latency", "gpu"):
        del old[key]
    for case in old["search"]["semantic"]["cases"]:
        del case["elapsed_ms"]
    for case in old["rag"]:
        del case["timings"], case["outcomes"]
    (tmp_path / "old.json").write_text(json.dumps(old), encoding="utf-8")

    _, out, _ = evaluate("new.json", "--rag", baseline="old.json", gpu=[_sample(1)])
    assert "検索: semantic: 比較2問" in out
    assert "RAG回答: 比較3問" in out
    assert "rag 合計: 中央値2303 → 2303（+0）" in out
    assert "GPUメモリ: 前回の記録がないため、比べません" in out
    _, out, _ = evaluate("new2.json", baseline="old.json")
    assert "応答時間: 前回と共通の記録がないため、比べません" in out


@pytest.mark.parametrize("args", [["--repeat", "0"], ["--warmup", "-1"], ["--warmup", "2"]])
def test_bad_counts_are_rejected_before_asking(tmp_path, args):
    """答えのある質問は2問なので、2件除くと検索の時間が残らない。"""
    questions = tmp_path / "questions.yaml"
    questions.write_text(QUESTIONS, encoding="utf-8")
    with respx.mock, pytest.raises(SystemExit):
        main([str(questions), "--base-url", "http://api.test", *args])
