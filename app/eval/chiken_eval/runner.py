"""chiken-apiへ質問を投げて、検索（Recall@k / MRR）とRAG回答を評価するCLI。

使い方:
  python -m chiken_eval.runner <questions.yaml> [--base-url URL] [--k 1,3,5,10]
                                 [--mode semantic,hybrid] [--rag]
                                 [--output FILE] [--label TEXT] [--baseline FILE]
                                 [--repeat N] [--warmup N]

--mode に複数の検索方式を指定すると、方式ごとの結果を並べて比較できる（Phase 4）。
--rag を付けると、/chat の回答（根拠の取得・引用・回答を控えたか）も評価する。
--output で結果をJSONに保存し、--baseline で以前の結果と質問ごとに比べる。
--repeat で質問を繰り返し、--warmup で最初の数回を応答時間の集計から外す。
実験条件（コード・文書・索引・モデル・設定）は、app/scripts/staging.sh から実行すると結果に残る。
GPUメモリの使用量も同じ（Issue #146）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from .conditions import UNKNOWN, collect, compare_conditions, is_recorded, normalize
from .metrics import (
    Comparison,
    EvalCase,
    EvalResult,
    RagResult,
    answerable,
    build_rag_result,
    build_result,
    compare_outcomes,
    compare_ranks,
    is_hit_at_k,
    is_rag_success,
    mean_reciprocal_rank,
    rag_outcome,
    recall_at_k,
    summarize_rag,
)
from .performance import (
    GPU_LOG_ENV,
    load_gpu_log,
    print_gpu,
    print_latency,
    print_performance_comparison,
    summarize_latency,
)

SEARCH_MODES = ("semantic", "hybrid")


def load_cases(path: str) -> list[EvalCase]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    cases: list[EvalCase] = []
    for raw in data.get("cases", []):
        cases.append(
            EvalCase(
                query=raw["query"],
                expected_urls=tuple(raw.get("expected_urls", [])),
                type=str(raw.get("type") or ""),
            )
        )
    return cases


def run(
    cases: Sequence[EvalCase],
    base_url: str,
    max_k: int,
    timeout: float = 30.0,
    mode: str = "semantic",
) -> list[EvalResult]:
    """答えのある質問（expected_urlsあり）だけを /search に投げて評価する。"""
    results: list[EvalResult] = []
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        for case in cases:
            if not answerable(case):
                continue
            started = time.perf_counter()
            resp = client.get("/search", params={"q": case.query, "limit": max_k, "mode": mode})
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            resp.raise_for_status()
            body = resp.json()
            urls = [r["url"] for r in body.get("results", [])]
            results.append(build_result(case, urls, elapsed_ms))
    return results


def run_rag(cases: Sequence[EvalCase], base_url: str, timeout: float = 180.0) -> list[RagResult]:
    """全質問を /chat に投げて評価する（LLMの生成を待つためタイムアウトは長め）。"""
    results: list[RagResult] = []
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        for case in cases:
            resp = client.post("/chat", json={"question": case.query})
            resp.raise_for_status()
            results.append(build_rag_result(case, resp.json()))
    return results


def print_report(results: Sequence[EvalResult], ks: Sequence[int], mode: str = "semantic") -> None:
    print(f"[検索: {mode}] 評価対象: {len(results)}問")
    for r in results:
        if r.hit_ranks:
            print(f"  [HIT ] rank={min(r.hit_ranks)}  {r.case.query}")
        else:
            print(f"  [MISS] rank=-  {r.case.query}")
    print()
    for k in ks:
        print(f"Recall@{k}: {recall_at_k(list(results), k):.3f}")
    print(f"MRR: {mean_reciprocal_rank(list(results)):.3f}")


def print_comparison(results_by_mode: dict[str, list[EvalResult]], ks: Sequence[int]) -> None:
    modes = list(results_by_mode)
    print("[検索方式の比較]")
    print("指標".ljust(12) + "".join(m.rjust(10) for m in modes))
    for k in ks:
        row = "".join(f"{recall_at_k(results_by_mode[m], k):10.3f}" for m in modes)
        print(f"Recall@{k}".ljust(12) + row)
    row = "".join(f"{mean_reciprocal_rank(results_by_mode[m]):10.3f}" for m in modes)
    print("MRR".ljust(12) + row)


def print_rag_report(results: Sequence[RagResult]) -> None:
    summary = summarize_rag(list(results))
    print(f"[RAG回答] 評価対象: {len(results)}問")
    for r in results:
        print(f"  [{rag_outcome(r)}] {r.total_ms / 1000:.1f}s  {r.case.query}")
    print()
    print(f"答えのある質問: {summary.answerable_count}問")
    print(f"  回答した割合:           {summary.answered_rate:.3f}")
    print(f"  正解文書が根拠に入った: {summary.source_hit_rate:.3f}")
    print(f"  正解文書を引用した:     {summary.cited_hit_rate:.3f}")
    print(f"答えのない質問: {summary.unanswerable_count}問")
    print(f"  回答を控えた割合:       {summary.abstain_rate_unanswerable:.3f}")
    print(f"平均回答時間: {summary.mean_total_ms / 1000:.1f}秒")


def print_by_type(
    results_by_mode: dict[str, list[EvalResult]], rag_results: Sequence[RagResult], k: int
) -> None:
    """質問の種類（type）ごとに、成功した件数を出す。typeが1つもなければ何も出さない。"""
    rows: list[tuple[str, dict[str, list[bool]]]] = []
    for mode, results in results_by_mode.items():
        groups: dict[str, list[bool]] = {}
        for r in results:
            groups.setdefault(r.case.type, []).append(is_hit_at_k(r, k))
        rows.append((f"{mode} 上位{k}件に正解", groups))
    if rag_results:
        groups = {}
        for r in rag_results:
            groups.setdefault(r.case.type, []).append(is_rag_success(r))
        rows.append(("RAG 正解を引用/正しく控えた", groups))
    if not any(t for _, groups in rows for t in groups):
        return
    print("[種類別]")
    for title, groups in rows:
        counts = ", ".join(f"{t or '(未指定)'} {sum(v)}/{len(v)}" for t, v in groups.items())
        print(f"  {title}: {counts}")
    print()


def print_unstable_answers(rag_rounds: Sequence[Sequence[RagResult]]) -> None:
    """繰り返しの間に、RAG回答の判定が変わった質問を出す。"""
    if len(rag_rounds) < 2:
        return
    rows = [[rag_outcome(r) for r in results] for results in zip(*rag_rounds, strict=True)]
    unstable = [(rag_rounds[0][i], o) for i, o in enumerate(rows) if len(set(o)) > 1]
    print(f"[RAG回答の揺れ] {len(rag_rounds)}回のうちに判定が変わった質問: {len(unstable)}問")
    for result, outcomes in unstable:
        print(f"  {' / '.join(outcomes)}  {result.case.query}")
    print()


def questions_hash(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_latency(
    search_rounds: dict[str, list[list[EvalResult]]], rag_rounds: list[list[RagResult]], warmup: int
) -> dict[str, Any]:
    """検索方式とRAG回答ごとの、応答時間の集計。最初のwarmup件は、それぞれから除く。"""
    latency = {
        f"search:{mode}": summarize_latency(
            [[{"elapsed_ms": r.elapsed_ms} for r in results] for results in rounds], warmup
        )
        for mode, rounds in search_rounds.items()
    }
    latency["rag"] = summarize_latency(
        [
            [r.timings | {"total_ms": r.total_ms} if r.timings else {} for r in results]
            for results in rag_rounds
        ],
        warmup,
    )
    return latency


def build_report(
    search_rounds: dict[str, list[list[EvalResult]]],
    rag_rounds: list[list[RagResult]],
    ks: Sequence[int],
    questions_sha256: str,
    label: str = "",
    conditions: dict[str, Any] | None = None,
    warmup: int = 0,
    gpu: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """保存用の結果。後から比べられるよう、条件と質問ごとの結果を両方残す。

    繰り返したときの精度と回答は1回目のもの。時間とRAG回答の判定は、すべての回を残す。
    """
    repeat = max([len(rag_rounds), *(len(rounds) for rounds in search_rounds.values())])
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "label": label,
        "questions_sha256": questions_sha256,
        "max_k": max(ks),
        "conditions": normalize(conditions),
        "measurement": {"repeat": repeat, "warmup": warmup},
        "latency": build_latency(search_rounds, rag_rounds, warmup),
        "gpu": gpu,
        "search": {
            mode: {
                "recall": {str(k): recall_at_k(rounds[0], k) for k in ks},
                "mrr": mean_reciprocal_rank(rounds[0]),
                "cases": [
                    {
                        "query": r.case.query,
                        "type": r.case.type,
                        "rank": min(r.hit_ranks) if r.hit_ranks else None,
                        "elapsed_ms": [results[i].elapsed_ms for results in rounds],
                    }
                    for i, r in enumerate(rounds[0])
                ],
            }
            for mode, rounds in search_rounds.items()
        },
        "rag": [
            {
                "query": r.case.query,
                "type": r.case.type,
                "outcome": rag_outcome(r),
                "answer": r.answer,
                "source_urls": list(r.source_urls),
                "cited_urls": list(r.cited_urls),
                "total_ms": r.total_ms,
                "timings": [results[i].timings for results in rag_rounds],
                "outcomes": [rag_outcome(results[i]) for results in rag_rounds],
            }
            for i, r in enumerate(rag_rounds[0] if rag_rounds else [])
        ],
    }


def print_baseline_comparison(baseline: dict[str, Any], report: dict[str, Any]) -> None:
    label = f"（{baseline['label']}）" if baseline.get("label") else ""
    print(f"[前回との比較] 前回: {baseline['created_at']}{label}")
    if baseline["questions_sha256"] != report["questions_sha256"]:
        print("  注意: 質問セットが前回と違います。共通の質問だけを比べます。")
    if baseline["max_k"] != report["max_k"]:
        print("  注意: --k の最大値が前回と違うため、「圏外」の範囲が異なります。")
    _print_condition_changes(baseline.get("conditions"), report["conditions"])

    compared_any = False
    for mode, current in report["search"].items():
        previous = baseline["search"].get(mode)
        if previous is None:
            continue
        compared_any = True
        before = {c["query"]: c["rank"] for c in previous["cases"]}
        after = {c["query"]: c["rank"] for c in current["cases"]}
        _print_changes(f"検索: {mode}", compare_ranks(before, after))
    if baseline["rag"] and report["rag"]:
        compared_any = True
        before = {c["query"]: c["outcome"] for c in baseline["rag"]}
        after = {c["query"]: c["outcome"] for c in report["rag"]}
        _print_changes("RAG回答", compare_outcomes(before, after))
    if not compared_any:
        print("  比べられる結果がありません（--mode / --rag を前回とそろえてください）。")
    print_performance_comparison(baseline, report)


def _print_condition_changes(before: Any, after: dict[str, Any]) -> None:
    missing = [name for name, c in (("前回", before), ("今回", after)) if not is_recorded(c)]
    if missing:
        print(f"  注意: {'と'.join(missing)}の結果に実験条件がないため、条件の違いは分かりません。")
        return
    before = normalize(before)
    diff = compare_conditions(before, after)
    print(f"  実験条件の違い: {len(diff.changed)}項目")
    for name, old, new in diff.changed:
        print(f"    {name}: {old} → {new}")
    if len(diff.factors) >= 2:
        print(
            f"  警告: 条件が2つ以上違います（{', '.join(diff.factors)}）。"
            "どの変更の影響か区別できません。"
        )
    versions = (before["documents"]["sha256"], after["documents"]["sha256"])
    if UNKNOWN in versions:
        print("  警告: 文書の版が不明なため、同じ文書で比べているか分かりません。")
    elif versions[0] != versions[1]:
        print("  警告: 文書の版が前回と違います。")
    if diff.unknown:
        print(f"  同じか確かめられない条件: {', '.join(diff.unknown_groups)}")


def _print_changes(title: str, comparison: Comparison) -> None:
    print(
        f"  {title}: 比較{comparison.compared}問, "
        f"改善{len(comparison.improved)}問, 悪化{len(comparison.regressed)}問"
    )
    for mark, changes in (("悪化", comparison.regressed), ("改善", comparison.improved)):
        for c in changes:
            print(f"    [{mark}] {c.before} → {c.after}  {c.query}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chiken Search 検索・RAG評価ツール")
    parser.add_argument("questions_file", help="質問セットYAMLファイルのパス")
    parser.add_argument("--base-url", default="http://api:8000", help="chiken-apiのベースURL")
    parser.add_argument("--k", default="1,3,5,10", help="カンマ区切りのRecall@k一覧")
    parser.add_argument(
        "--mode",
        default="semantic",
        help="カンマ区切りの検索方式（semantic, hybrid）。複数指定すると比較表を出す",
    )
    parser.add_argument("--rag", action="store_true", help="/chat のRAG回答も評価する")
    parser.add_argument("--output", help="結果を保存するJSONファイル")
    parser.add_argument("--label", default="", help="結果に付けるメモ（何を変えたか等）")
    parser.add_argument("--baseline", help="比べる相手（以前 --output で保存したJSONファイル）")
    parser.add_argument(
        "--repeat", type=int, default=1, help="質問セット全体を繰り返す回数（応答時間の揺れを測る）"
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help="応答時間の集計から外す、最初の件数（検索方式とRAGのそれぞれから外す）",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1 or args.warmup < 0:
        parser.error("--repeat は1以上、--warmup は0以上にしてください")

    ks = [int(x) for x in args.k.split(",")]
    max_k = max(ks)
    modes = [m.strip() for m in args.mode.split(",") if m.strip()]
    unknown = [m for m in modes if m not in SEARCH_MODES]
    if unknown:
        parser.error(f"不明な検索方式です: {', '.join(unknown)}（{', '.join(SEARCH_MODES)}）")

    cases = load_cases(args.questions_file)
    if not cases:
        print("評価対象の質問がありません。questions.yamlを確認してください。", file=sys.stderr)
        return 1
    searchable = sum(1 for c in cases if answerable(c))
    counts = [n * args.repeat for n in (searchable, len(cases) if args.rag else 0) if n]
    if counts and args.warmup >= min(counts):
        parser.error(f"--warmup が多すぎます。{min(counts)}件より少なくしてください")

    # 評価には時間がかかるため、ファイルの問題は質問を投げる前に見つける。
    baseline = None
    if args.baseline:
        try:
            baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            parser.error(f"--baseline を読めません: {exc}")
    if args.output:
        if Path(args.output).exists():
            parser.error(f"--output のファイルが既にあります: {args.output}")
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)

    conditions = collect()
    started = time.time()
    # 同じ質問を続けて送ると、推論サーバに残った前回の計算で速くなるため、質問セットごとに繰り返す。
    search_rounds: dict[str, list[list[EvalResult]]] = {}
    for mode in modes:
        search_rounds[mode] = [
            run(cases, args.base_url, max_k, mode=mode) for _ in range(args.repeat)
        ]
        print_report(search_rounds[mode][0], ks, mode=mode)
        print()
    results_by_mode = {mode: rounds[0] for mode, rounds in search_rounds.items()}
    if len(modes) > 1:
        print_comparison(results_by_mode, ks)
        print()

    rag_rounds: list[list[RagResult]] = []
    if args.rag:
        rag_rounds = [run_rag(cases, args.base_url) for _ in range(args.repeat)]
        print_rag_report(rag_rounds[0])
        print()
        print_unstable_answers(rag_rounds)
    gpu = load_gpu_log(os.environ.get(GPU_LOG_ENV), started)

    print_by_type(results_by_mode, rag_rounds[0] if rag_rounds else [], max_k)

    report = build_report(
        search_rounds,
        rag_rounds,
        ks,
        questions_hash(args.questions_file),
        args.label,
        conditions,
        args.warmup,
        gpu,
    )
    print_latency(report["latency"])
    print_gpu(gpu)
    if args.output:
        Path(args.output).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"結果を保存しました: {args.output}")
    if baseline is not None:
        print_baseline_comparison(baseline, report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
