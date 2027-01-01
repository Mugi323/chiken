"""評価中のGPUメモリを、ホスト側で一定間隔に記録する（Issue #146）。staging.sh から呼ばれる。

`nvidia-smi` で調べ、1回の結果を1行のJSONとして追記する。止められるまで動き続ける。
評価ツール（app/eval/chiken_eval/performance.py）が、評価の最後に読んで集計する。

検証環境のコンテナかどうかは、プロセスの /proc/<pid>/cgroup にあるコンテナのIDで見分ける。
GPUはほかの利用者と共有しているため、検証環境以外は合計だけを残し、プロセス名やPIDは書かない。
サーバに追加のインストールをせずに済むよう、標準ライブラリだけを使う。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

GPU_QUERY = "--query-gpu=memory.used,memory.total,utilization.gpu"
PROCESS_QUERY = "--query-compute-apps=pid,used_memory"


def query(option: str) -> list[list[int | None]]:
    """nvidia-smi の結果を行ごとの数値にする。数値でないもの（[N/A] など）は None。"""
    result = subprocess.run(
        ["nvidia-smi", option, "--format=csv,noheader,nounits"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return [
        [int(v) if v.strip().isdigit() else None for v in line.split(",")]
        for line in result.stdout.splitlines()
        if line.strip()
    ]


def service_of(pid: int, containers: dict[str, str], proc: Path) -> str | None:
    """PIDが動いている検証環境のサービス名。検証環境の外のプロセスなら None。"""
    try:
        cgroup = (proc / str(pid) / "cgroup").read_text(encoding="utf-8")
    except OSError:
        return None
    return next((name for cid, name in containers.items() if cid in cgroup), None)


def _sum(values: list[int | None]) -> int | None:
    return None if None in values else sum(v for v in values if v is not None)


def sample(containers: dict[str, str], proc: Path = Path("/proc")) -> dict:
    """1回分の記録。単位はMiBと%。調べられなかった値は None にする。"""
    now = time.time()
    gpus = query(GPU_QUERY)
    found: dict[str | None, list[int | None]] = {}
    for pid, used in query(PROCESS_QUERY):
        name = None if pid is None else service_of(pid, containers, proc)
        found.setdefault(name, []).append(used)
    utilization = [row[2] for row in gpus if row[2] is not None]
    return {
        "time": now,
        # 見つからないサービスは、使っていないのか見分けられないのか分からないため、0にしない。
        "services": {n: _sum(found[n]) if n in found else None for n in containers.values()},
        "other": _sum(found.get(None, [])),
        "used": _sum([row[0] for row in gpus]),
        "capacity": _sum([row[1] for row in gpus]),
        # GPUが複数あるときは、一番使われているもの。
        "utilization": max(utilization) if utilization else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="評価中のGPUメモリを記録する")
    parser.add_argument("--output", type=Path, required=True, help="記録を追記するファイル")
    parser.add_argument("--interval", type=float, default=1.0, help="記録する間隔（秒）")
    parser.add_argument("containers", nargs="*", help="<コンテナのID>=<サービス名>")
    args = parser.parse_args(argv)
    containers = dict(c.split("=", 1) for c in args.containers)

    parent = os.getppid()
    failed = False
    # 呼び出し元が強制終了されたときに、残って動き続けないようにする。
    while os.getppid() == parent:
        started = time.monotonic()
        try:
            line = json.dumps(sample(containers))
        except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
            if not failed:
                print(f"[GPUの記録] 調べられない回がありました: {exc}", file=sys.stderr)
            failed = True
        else:
            with args.output.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        time.sleep(max(args.interval - (time.monotonic() - started), 0.1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
