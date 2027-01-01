"""staging.sh を、偽のdocker・nvidia-smiと本物の `docker compose config` で動かすための準備。

コンテナは起動しない。構成の解決だけは本物のComposeに任せ（デーモンもGPUも要らない）、
それ以外のdockerの呼び出しは記録だけする。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2]

FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_LOG"
case " $* " in
  *" config "*)
    [[ "$REAL_COMPOSE" == *docker-compose* ]] && shift
    exec "$REAL_COMPOSE" "$@" ;;
  *" ps -q "*) printf '%s\n' $FAKE_RUNNING ;;
  *" exec "*) cat "$FAKE_DATA/models.txt" 2>/dev/null ;;
  *" run "*)
    if [[ -n "${FAKE_GPU_COPY:-}" ]]; then
      args="$*"
      name="${args##*CHIKEN_EVAL_GPU_LOG=/app/results/}"
      log="$FAKE_DATA/data/results/${name%% *}"
      for _ in {1..100}; do [[ -s "$log" ]] && break; command -p sleep 0.1; done
      cp "$log" "$FAKE_DATA/gpu.jsonl"
    fi
    exit "${FAKE_RUN_STATUS:-0}" ;;
  *"com.docker.compose.service"*) for name in $FAKE_RUNNING; do echo "id-$name $name"; done ;;
  " inspect --format "*) echo image-id ;;
  " inspect "*) cat "$FAKE_DATA/containers.json" ;;
  " image inspect "*) cat "$FAKE_DATA/images.json" ;;
  " volume inspect "*) echo "${FAKE_VOLUME_CREATED:-}" ;;
  *" ps --services "*) printf '%s\n' $FAKE_RUNNING ;;
  *" up "*) echo "STAGING_CODE=$STAGING_CODE" >>"$FAKE_LOG"; exit "${FAKE_UP_STATUS:-0}" ;;
  " info "*) echo / ;;
  " volume ls "*) printf '%s\n' $FAKE_VOLUMES ;;
esac
"""
FAKE_COMMANDS = {
    "docker": FAKE_DOCKER,
    "python3": '#!/usr/bin/env bash\nexec "$TEST_PYTHON" "$@"\n',
    "nvidia-smi": r"""#!/usr/bin/env bash
[[ -n "$FAKE_GPU" ]] || exit 9
case "$*" in
  *memory.used,memory.total,utilization.gpu*) echo "10566, 24576, 5" ;;
  *compute-apps*) echo "999999999, 10510" ;;
  *) printf "%s\n" $FAKE_GPU ;;
esac
""",
    # 待機時の記録を待つ時間を省く。
    "sleep": "#!/usr/bin/env bash\n",
    "free": '#!/usr/bin/env bash\necho "total used free"\necho "Mem: 1 1 1 1 1 $FAKE_MEMORY"\n',
    "df": '#!/usr/bin/env bash\necho header\necho "disk 1 1 $FAKE_DISK 1% /"\n',
}


def _find_compose() -> list[str] | None:
    docker = shutil.which("docker")
    if docker:
        version = subprocess.run([docker, "compose", "version"], capture_output=True)
        if version.returncode == 0:
            return [docker, "compose"]
    standalone = shutil.which("docker-compose")
    return [standalone] if standalone else None


def _find_bash() -> str | None:
    bash = shutil.which("bash")
    # Windowsの System32\bash.exe はWSLを起動してしまうため使わない。
    return None if bash and "system32" in bash.lower() else bash


class Staging:
    """一時フォルダに置いた検証環境。"""

    def __init__(self, root: Path, compose: list[str], bash: str) -> None:
        self.app = root / "clone" / "app"
        self.data = root / "data"
        self.log = root / "docker.log"
        self.bash = bash
        self.compose = compose
        self.app.mkdir(parents=True)
        for name in ("config", "scripts"):
            shutil.copytree(APP / name, self.app / name, ignore=shutil.ignore_patterns("*.env"))
        for name in ("compose.yaml", "compose.staging.yaml"):
            shutil.copy(APP / name, self.app / name)
        (self.app / "staging").mkdir()
        for name in ("check.py", "conditions.py", "gpu.py"):
            shutil.copy(APP / "staging" / name, self.app / "staging" / name)
        (self.app / "indexer" / "chiken_indexer").mkdir(parents=True)
        for name in ("documents", "questions", "results"):
            (self.data / name).mkdir(parents=True)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name, body in FAKE_COMMANDS.items():
            (fake_bin / name).write_text(body, encoding="utf-8", newline="\n")
            (fake_bin / name).chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "PYTHONUTF8": "1",
            "REAL_COMPOSE": compose[0],
            "TEST_PYTHON": sys.executable,
            "FAKE_LOG": str(self.log),
            "FAKE_DATA": root.as_posix(),
            "FAKE_RUNNING": "",
            "FAKE_VOLUMES": "",
            # 本番サーバの実測（2027-01-01）と同じ空き。
            "FAKE_GPU": "13569",
            "FAKE_MEMORY": "11264",
            "FAKE_DISK": "233472",
        }
        example = (self.app / "config" / "staging.env.example").read_text(encoding="utf-8")
        for key, value in {
            "CHIKEN_STAGING_DIR": self.data.as_posix(),
            "QDRANT__SERVICE__API_KEY": "test-key",
            "QDRANT_API_KEY": "test-key",
            "LLAMA_API_KEY": "test-key",
        }.items():
            example = example.replace(f"\n{key}=\n", f"\n{key}={value}\n")
        self.env_file = self.app / "config" / "staging.env"
        self.env_file.write_text(example, encoding="utf-8", newline="\n")

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, str(self.app / "scripts" / "staging.sh"), *args],
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.app / name
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def started(self) -> list[str]:
        """コンテナを作る呼び出し。"""
        return [c for c in self.calls() if " up " in c or " run " in c]


@pytest.fixture
def staging(tmp_path: Path) -> Staging:
    compose, bash = _find_compose(), _find_bash()
    if not compose or not bash:
        # CIでは、確かめないまま成功にしない。
        reason = "docker compose と bash が必要です"
        pytest.fail(reason) if os.environ.get("CI") else pytest.skip(reason)
    return Staging(tmp_path, compose, bash)
