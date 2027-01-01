"""応答時間とGPUメモリの集計と、前回との比較（Issue #146）。

応答時間は質問ごとに測った値から、GPUメモリは検証用のスクリプト（app/scripts/staging.sh）が
ホスト側で記録したファイルから集計する。このコンテナからはDockerもGPUも操作しない。
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# GPUメモリの記録ファイルの場所を受け取る環境変数。
GPU_LOG_ENV = "CHIKEN_EVAL_GPU_LOG"

# 1回の質問でかかった時間（処理の名前 → ミリ秒）。
Times = dict[str, int]

STAGES = {
    "elapsed_ms": "応答時間",
    "rewrite_ms": "質問の書き換え",
    "search_ms": "検索",
    "rerank_ms": "Rerank",
    "llm_ms": "LLM",
    "total_ms": "合計",
}


def percentile(values: Sequence[float], percent: int) -> float:
    """最近順位法。補間せず、実際に測った値のどれかを返す。"""
    ordered = sorted(values)
    return ordered[max(math.ceil(len(ordered) * percent / 100), 1) - 1]


def summarize_latency(rounds: Sequence[Sequence[Times]], warmup: int = 0) -> dict[str, Any]:
    """処理ごとの集計。roundsは繰り返しごとの、質問順に並んだ測定値。最初のwarmup件は数えない。"""
    # (何問目か, 何回目か) → 測定値
    measured: dict[str, dict[tuple[int, int], int]] = {}
    sent = 0
    for round_index, times_list in enumerate(rounds):
        for case_index, times in enumerate(times_list):
            sent += 1
            if sent <= warmup:
                continue
            for stage, value in times.items():
                # 根拠がなく回答を控えたとき、APIは llm_ms を0で返す。LLMの時間には数えない。
                if stage == "llm_ms" and value == 0:
                    continue
                measured.setdefault(stage, {})[case_index, round_index] = value
    order = [*STAGES, *(s for s in measured if s not in STAGES)]
    return {s: _summarize_stage(measured[s], len(rounds)) for s in order if s in measured}


def _summarize_stage(measured: dict[tuple[int, int], int], repeat: int) -> dict[str, Any]:
    values = list(measured.values())
    by_case: dict[int, list[int]] = {}
    for (case_index, _), value in measured.items():
        by_case.setdefault(case_index, []).append(value)
    # 回ごとの中央値は、同じ質問どうしで比べるため、すべての回で測れた質問だけで出す。
    complete = [i for i, v in by_case.items() if len(v) == repeat]
    spreads = [max(v) - min(v) for v in by_case.values() if len(v) > 1]
    return {
        "count": len(values),
        "median": statistics.median(values),
        "p95": percentile(values, 95),
        "max": max(values),
        "round_medians": [
            statistics.median(measured[i, r] for i in complete) for r in range(repeat)
        ]
        if complete and repeat > 1
        else [],
        # 同じ質問を繰り返したときの、最大と最小の差。
        "case_spread": {"median": statistics.median(spreads), "max": max(spreads)}
        if spreads
        else None,
    }


def print_latency(latency: dict[str, Any]) -> None:
    if not any(latency.values()):
        return
    print("[応答時間]（ミリ秒）")
    for target, stages in latency.items():
        for stage, s in stages.items():
            print(
                f"  {target} {STAGES.get(stage, stage)}: 中央値{s['median']:.0f}, "
                f"95パーセンタイル{s['p95']:.0f}, 最大{s['max']:.0f}（{s['count']}件）"
            )
            if s["round_medians"]:
                print(f"    揺れ: 回ごとの中央値 {_range(s)}", end="")
                spread = s["case_spread"]
                print(f", 同じ質問の差 中央値{spread['median']:.0f}・最大{spread['max']:.0f}")
    print()


def _range(stage: dict[str, Any]) -> str:
    medians = stage["round_medians"]
    return f"{min(medians):.0f}〜{max(medians):.0f}" if medians else "1回だけ測定"


# --- GPUメモリ ---


def load_gpu_log(path: str | None, started: float) -> dict[str, Any] | None:
    """記録ファイルを集計する。記録がなければ None（GPUのない環境など）。

    startedは最初の質問を送った時刻。それより前を待機時、後を評価中とする。
    """
    if not path:
        return None
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    samples = []
    for line in lines:
        try:
            samples.append(json.loads(line))
        except ValueError:
            continue  # 書き込みの途中の行
    return summarize_gpu(samples, started)


def summarize_gpu(samples: Sequence[dict[str, Any]], started: float) -> dict[str, Any] | None:
    """単位はMiB。調べられなかった値は None のまま残し、0とは区別する。"""
    if not samples:
        return None
    idle = [s for s in samples if s["time"] < started]
    running = [s for s in samples if s["time"] >= started]

    def memory(pick: Any) -> dict[str, Any]:
        before = [v for s in idle if (v := pick(s)) is not None]
        during = [v for s in running if (v := pick(s)) is not None]
        return {
            "idle": statistics.median(before) if before else None,
            "max": max(during) if during else None,
        }

    def total(sample: dict[str, Any]) -> int | None:
        values = sample["services"].values()
        return sum(values) if values and None not in values else None

    def utilization(part: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
        values = [s["utilization"] for s in part if s["utilization"] is not None]
        return {"median": statistics.median(values), "max": max(values)} if values else None

    names = dict.fromkeys(name for s in samples for name in s["services"])
    return {
        "samples": {"idle": len(idle), "running": len(running)},
        "services": {n: memory(lambda s, n=n: s["services"].get(n)) for n in names},
        "total": memory(total),
        "other": memory(lambda s: s["other"]),
        "device": memory(lambda s: s["used"]),
        "device_capacity": samples[-1]["capacity"],
        "utilization": {"idle": utilization(idle), "running": utilization(running)},
    }


def _memory_rows(gpu: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        **gpu["services"],
        "検証環境の合計": gpu["total"],
        "ほか（本番など）": gpu["other"],
        "GPU全体": gpu["device"],
    }


def _mib(value: float | None) -> str:
    return "不明" if value is None else f"{value:.0f}"


def print_gpu(gpu: dict[str, Any] | None) -> None:
    if gpu is None:
        print("[GPUメモリ] 記録なし")
        print()
        return
    count = gpu["samples"]
    print(f"[GPUメモリ]（MiB、記録: 待機時{count['idle']}回・評価中{count['running']}回）")
    for name, row in _memory_rows(gpu).items():
        print(f"  {name}: 待機時{_mib(row['idle'])}, 最大{_mib(row['max'])}")
    for name, key in (("待機時", "idle"), ("評価中", "running")):
        used = gpu["utilization"][key]
        text = f"中央値{used['median']:.0f}%, 最大{used['max']:.0f}%" if used else "不明"
        print(f"  GPU全体の使用率（{name}）: {text}")
    print()


# --- 前回との比較 ---


def _latency_of(report: dict[str, Any]) -> dict[str, Any]:
    if "latency" in report:
        return report["latency"]
    # 以前の形式の結果。RAG回答の合計時間だけが、質問ごとに残っている。
    times = [{"total_ms": c["total_ms"]} for c in report["rag"]]
    return {"rag": summarize_latency([times])}


def print_performance_comparison(before: dict[str, Any], after: dict[str, Any]) -> None:
    _print_latency_changes(before, after)
    old, new = before.get("gpu"), after["gpu"]
    if old is None or new is None:
        if old or new:
            print(f"  GPUメモリ: {'前回' if old is None else '今回'}の記録がないため、比べません。")
        return
    print("  GPUメモリ（MiB、前回 → 今回）:")
    old_rows, new_rows = _memory_rows(old), _memory_rows(new)
    empty = {"idle": None, "max": None}
    for name in dict.fromkeys([*new_rows, *old_rows]):
        a, b = old_rows.get(name, empty), new_rows.get(name, empty)
        print(
            f"    {name}: 待機時{_change(a['idle'], b['idle'])}, 最大{_change(a['max'], b['max'])}"
        )


def _print_latency_changes(before: dict[str, Any], after: dict[str, Any]) -> None:
    old, new = _latency_of(before), _latency_of(after)
    shared = [(t, s) for t, stages in new.items() for s in stages if s in old.get(t, {})]
    if not shared:
        print("  応答時間: 前回と共通の記録がないため、比べません。")
        return
    print("  応答時間（ミリ秒、前回 → 今回）:")
    default = {"repeat": 1, "warmup": 0}
    a, b = before.get("measurement", default), after.get("measurement", default)
    if a != b:
        print(
            f"    注意: 測り方が違います（繰り返し {a['repeat']} → {b['repeat']}回, "
            f"除いた件数 {a['warmup']} → {b['warmup']}件）。"
        )
    if before["questions_sha256"] != after["questions_sha256"]:
        print("    注意: 時間は共通の質問だけでなく、それぞれの全質問の集計です。")
    for target, stage in shared:
        x, y = old[target][stage], new[target][stage]
        print(
            f"    {target} {STAGES.get(stage, stage)}: "
            f"中央値{_change(x['median'], y['median'])}, "
            f"95パーセンタイル{_change(x['p95'], y['p95'])}, "
            f"最大{_change(x['max'], y['max'])}, 件数{x['count']} → {y['count']}"
        )
        if x["round_medians"] or y["round_medians"]:
            print(f"      回ごとの中央値: {_range(x)} → {_range(y)}")


def _change(before: float | None, after: float | None) -> str:
    text = f"{_mib(before)} → {_mib(after)}"
    return text if before is None or after is None else f"{text}（{after - before:+.0f}）"
