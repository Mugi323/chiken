"""評価中のGPUメモリの記録（Issue #146）のテスト。"""

from __future__ import annotations

import json
import subprocess
import time

import pytest

import gpu

LLM_ID, API_ID = "a" * 64, "b" * 64


@pytest.fixture
def proc(tmp_path):
    """cgroup v2・v1 の検証環境のコンテナと、それ以外のプロセス。"""
    cgroups = {
        10: f"0::/system.slice/docker-{LLM_ID}.scope\n",
        11: f"12:memory:/docker/{LLM_ID}\n",
        20: f"0::/system.slice/docker-{'c' * 64}.scope\n",
        30: "0::/user.slice/user-1000.slice\n",
    }
    for pid, text in cgroups.items():
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cgroup").write_text(text, encoding="utf-8")
    return tmp_path


def fake_smi(monkeypatch, gpus, processes):
    def run(command, **_):
        text = gpus if command[1] == gpu.GPU_QUERY else processes
        return subprocess.CompletedProcess(command, 0, stdout=text, stderr="")

    monkeypatch.setattr(gpu.subprocess, "run", run)


def test_memory_is_grouped_by_container(monkeypatch, proc):
    processes = "10, 6000\n11, 26\n20, 3000\n30, 70\n99, 5\n"
    fake_smi(monkeypatch, "9200, 24576, 45\n", processes)
    found = gpu.sample({LLM_ID: "llm", API_ID: "reranker"}, proc)
    assert found.pop("time") == pytest.approx(time.time(), abs=60)
    assert found == {
        "services": {"llm": 6026, "reranker": None},
        "other": 3075,
        "used": 9200,
        "capacity": 24576,
        "utilization": 45,
    }


def test_values_that_are_not_available(monkeypatch, proc):
    fake_smi(monkeypatch, "100, 4096, [N/A]\n", "10, [N/A]\n")
    found = gpu.sample({LLM_ID: "llm"}, proc)
    assert found["services"] == {"llm": None}
    assert found["other"] == 0
    assert found["utilization"] is None


def test_multiple_gpus(monkeypatch, proc):
    fake_smi(monkeypatch, "100, 4096, 5\n200, 4096, 80\n", "10, 60\n10, 150\n")
    found = gpu.sample({LLM_ID: "llm"}, proc)
    assert (found["used"], found["capacity"], found["utilization"]) == (300, 8192, 80)
    assert found["services"] == {"llm": 210}


def test_one_failure_does_not_stop_the_log(monkeypatch, tmp_path, capsys):
    results = iter([subprocess.TimeoutExpired("nvidia-smi", 10), {"time": 1}, {"time": 2}])

    def sample(_):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    # 3回目の後に、呼び出し元がいなくなる。
    parents = iter([1, 1, 1, 1, 0])
    monkeypatch.setattr(gpu, "sample", sample)
    monkeypatch.setattr(gpu.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(gpu.time, "sleep", lambda _: None)
    output = tmp_path / "log"
    assert gpu.main(["--output", str(output), f"{LLM_ID}=llm"]) == 0
    assert output.read_text(encoding="utf-8") == '{"time": 1}\n{"time": 2}\n'
    assert "調べられない回" in capsys.readouterr().err


# --- staging.sh eval ---


@pytest.fixture
def lab(staging):
    (staging.data / "questions" / "q.yaml").write_text("cases: []", encoding="utf-8")
    staging.env["FAKE_RUNNING"] = "qdrant api embedding llm"
    return staging


def results(lab):
    return [p.name for p in (lab.data / "results").iterdir()]


@pytest.mark.parametrize("status", ["0", "1"])
def test_eval_records_the_gpu_and_cleans_up(lab, status):
    result = lab.run("eval", "q.yaml", FAKE_GPU_COPY="1", FAKE_RUN_STATUS=status)
    assert result.returncode == int(status), result.stderr
    [call] = lab.started()
    assert " -e CHIKEN_EVAL_GPU_LOG=/app/results/.gpu." in call
    assert "docker.sock" not in call
    lines = (lab.data.parent / "gpu.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    # APIなど、GPUを使わないサービスは入れない。
    assert set(record["services"]) == {"embedding", "llm"}
    # 止め忘れていれば、次の記録でファイルがもう一度できる。
    time.sleep(1.5)
    assert results(lab) == []


def test_eval_runs_without_a_gpu(lab):
    result = lab.run("eval", "q.yaml", FAKE_GPU="")
    assert result.returncode == 0, result.stderr
    assert "GPUメモリの記録を省いて" in result.stderr
    [call] = lab.started()
    assert call.endswith("-e CHIKEN_EVAL_GPU_LOG= eval /app/questions/q.yaml")
    assert results(lab) == []
