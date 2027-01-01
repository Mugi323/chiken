"""評価結果に残す実験条件を集める（Issue #145）。app/scripts/staging.sh から呼ばれる。

`docker inspect` などの結果には認証情報も入っている。ここで名前を決めた項目だけを取り出し、
それ以外は出力にもファイルにも書かない。取得できなかった項目は出力に含めず、
評価ツール（app/eval/chiken_eval/conditions.py）が「不明」と記録する。

    conditions.py index-begin / index-done   索引を作ったときの条件を、保存先の indexes/ に残す
    conditions.py eval                       評価ツールに渡す条件を、JSONで標準出力に出す

標準入力には、docker inspect（コンテナとイメージ）と docker compose config のJSONを続けて渡す。
サーバに追加のインストールをせずに済むよう、標準ライブラリだけを使う。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

INFERENCE = ("embedding", "reranker", "llm")
URL_KEYS = {"embedding": "EMBEDDING_URL", "reranker": "RERANKER_URL", "llm": "LLM_URL"}
# 設定されていない（コードや推論サーバの既定値で動く）ことが分かった項目。「不明」とは区別する。
UNSET = "未設定"

# 値を保存してよい設定。増やすときは、評価ツールの conditions.py の SETTINGS にも足す。
API_SETTINGS = (
    "API_SEARCH_DEFAULT_LIMIT",
    "API_SEARCH_MAX_LIMIT",
    "API_HYBRID_CANDIDATES",
    "LLM_MAX_TOKENS",
    "LLM_TIMEOUT_SECONDS",
    "RAG_TOP_K",
    "RAG_MIN_RERANK_SCORE",
    "RAG_HISTORY_MESSAGES",
)
API_SETTING_PREFIXES = ("API_", "LLM_", "RAG_")
# 推論サーバの起動引数のうち、値を保存してよいもの。別名は左の名前にそろえる。
FLAGS = {
    "--ctx-size": ("-c",),
    "--n-gpu-layers": ("-ngl", "--gpu-layers"),
    "--batch-size": ("-b",),
    "--ubatch-size": ("-ub",),
    "--parallel": ("-np",),
    "--cache-ram": ("-cram",),
    "--cache-type-k": ("-ctk",),
    "--cache-type-v": ("-ctv",),
    "--flash-attn": ("-fa",),
    "--reranking": ("--rerank",),
    "--auto-truncate": (),
    "--dtype": (),
    "--pooling": (),
    "--max-batch-tokens": (),
    "--max-client-batch-size": (),
}
# モデルを指定する引数。settings ではなく model に残す。
MODEL_FLAGS = {
    "--hf-repo": ("-hf", "-hfr"),
    "--hf-file": ("-hff",),
    "--model": ("-m",),
    "--model-id": (),
    "--revision": (),
}
IGNORED_FLAGS = {"--host", "--port"}
ENV_SETTINGS = ("LLAMA_ARG_CACHE_RAM",)
# 待ち受けの設定。結果に影響しない（イメージが最初から設定している）。
IGNORED_ENV = ("LLAMA_ARG_HOST", "LLAMA_ARG_PORT")
ALIASES = {
    alias: name
    for flags in (FLAGS, MODEL_FLAGS)
    for name, aliases in flags.items()
    for alias in (name, *aliases)
}
FLAG = re.compile(r"--?[a-zA-Z][a-zA-Z0-9-]*")
QUANTIZATION = re.compile(r"(?:^|[-_.:])(I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32)(?=[-_.]|$)", re.I)


def read_documents(text: str) -> list:
    """続けて出力された複数のJSONを読む。途中で壊れていたら、そこまでを使う。"""
    decoder, position, documents = json.JSONDecoder(), 0, []
    while True:
        while position < len(text) and text[position].isspace():
            position += 1
        try:
            document, position = decoder.raw_decode(text, position)
        except ValueError:
            return documents
        documents += document if isinstance(document, list) else [document]


class Inputs:
    """標準入力の内容を、コンテナ（サービス名ごと）・イメージ（IDごと）・構成に分ける。"""

    def __init__(self, text: str) -> None:
        self.containers: dict[str, dict] = {}
        self.images: dict[str, dict] = {}
        self.services: dict[str, dict] = {}
        for document in read_documents(text):
            if not isinstance(document, dict):
                continue
            if "services" in document:
                self.services = document["services"]
            elif "RepoDigests" in document:
                self.images[document.get("Id", "")] = document
            elif "State" in document:
                labels = (document.get("Config") or {}).get("Labels") or {}
                self.containers[labels.get("com.docker.compose.service", "")] = document


def _environment(container: dict) -> dict[str, str]:
    rows = (container.get("Config") or {}).get("Env") or []
    return dict(row.split("=", 1) for row in rows if "=" in row)


def _drop_empty(values: dict) -> dict:
    return {k: v for k, v in values.items() if v not in (None, "", {})}


def parse_code(text: str) -> dict:
    """`<コミット> clean|dirty` の形。片方だけ分からなければ、分かる方だけを残す。"""
    commit, _, state = text.partition(" ")
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        return {}
    return _drop_empty({"commit": commit, "dirty": {"clean": False, "dirty": True}.get(state)})


def parse_command(command: list[str]) -> tuple[dict, dict, list[str]]:
    """起動引数を、モデルの指定・保存する設定・値を保存しない引数の名前に分ける。"""
    model: dict = {}
    settings: dict = {}
    unrecorded: set[str] = set()
    tokens = list(command)
    while tokens:
        token, separator, value = tokens.pop(0).partition("=")
        if not FLAG.fullmatch(token):
            continue
        if not separator:
            has_value = bool(tokens) and not FLAG.match(tokens[0])
            value = tokens.pop(0) if has_value else True
        name = ALIASES.get(token)
        if name in MODEL_FLAGS:
            model[name] = value
        elif name in FLAGS:
            settings[name] = value
        elif token not in IGNORED_FLAGS:
            unrecorded.add(token)
    return model, settings, sorted(unrecorded)


def image_conditions(container: dict, images: dict[str, dict]) -> dict:
    name, _, digest = (container.get("Config") or {}).get("Image", "").partition("@")
    if not digest:
        # タグだけで指定したイメージ。タグの中身は変わりうるため、手元のイメージのdigestを使う。
        repository = re.sub(r":[^:/]*$", "", name)
        for row in images.get(container.get("Image", ""), {}).get("RepoDigests") or []:
            if row.partition("@")[0] in (repository, f"docker.io/{repository}"):
                digest = row.partition("@")[2]
    return _drop_empty({"name": name, "digest": digest})


def model_conditions(model: dict, files: list[tuple[str, str]]) -> dict:
    """モデルの指定と、コンテナの中のモデルファイル（ハッシュとパス）から、使っているものを選ぶ。

    以前に試した別のモデルがキャッシュに残っていることがある。1つに決められなければ記録しない。
    """
    repo, _, tag = str(model.get("--hf-repo") or model.get("--model-id") or "").partition(":")
    path = str(model.get("--model") or "")
    wanted = str(model.get("--hf-file") or path).rpartition("/")[2]
    name = repo or wanted

    def matches(file: str) -> bool:
        base = file.rpartition("/")[2]
        if path:
            return file == path
        # Hugging Faceの形（models--組織--名前/）と、llama.cppの以前の形（組織_名前_ファイル名）。
        owner, _, short = repo.partition("/")
        if f"/models--{owner}--{short}/" not in file and not base.startswith(f"{owner}_{short}_"):
            return False
        if wanted:
            return base == wanted or base.endswith(f"_{wanted}")
        return tag.lower() in base.lower()

    found = {(digest, file.rpartition("/")[2]) for digest, file in files if name and matches(file)}
    digest, file = found.pop() if len(found) == 1 else ("", wanted)
    quantization = ""
    for text in (file, tag, repo):
        match = QUANTIZATION.search(text)
        if match:
            quantization = match.group(1).upper()
            break
    return _drop_empty(
        {
            "name": name,
            "revision": model.get("--revision") or UNSET,
            "file": file,
            "sha256": digest,
            "quantization": quantization,
        }
    )


def service_conditions(container: dict, images: dict, files: list[tuple[str, str]]) -> dict:
    model, settings, unrecorded = parse_command((container.get("Config") or {}).get("Cmd") or [])
    environment = _environment(container)
    settings.update({k: environment[k] for k in ENV_SETTINGS if k in environment})
    unrecorded += sorted(
        k
        for k in environment
        if k.startswith("LLAMA_ARG_") and k not in (*ENV_SETTINGS, *IGNORED_ENV)
    )
    return {
        "image": image_conditions(container, images),
        "model": model_conditions(model, files),
        "settings": settings,
        "unrecorded": unrecorded,
    }


def inference_conditions(
    name: str, url: str, inputs: Inputs, files: list[tuple[str, str]]
) -> dict:
    """接続先が、検証環境の中のサービスなら独立、外なら共用（Issue #148）。"""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    if not host:
        return {}
    if host != name:
        # 本番などの推論は調べない。接続先にはIPアドレスが入ることがあるため、保存もしない。
        return {"placement": "共用"}
    if name not in inputs.containers:
        return {"placement": "独立（停止中）"}
    return {
        "placement": "独立",
        **service_conditions(inputs.containers[name], inputs.images, files),
    }


def read_record(path: Path | None, volume: str) -> dict:
    """索引を作ったときの記録。Qdrantのデータが作り直されていたら、別の索引の記録なので使わない。"""
    try:
        record = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(record, dict) or not volume or record.get("volume") != volume:
        return {}
    return record


def record_path(directory: Path, collection: str) -> Path | None:
    return directory / f"{collection}.json" if re.fullmatch(r"\w[\w.-]*", collection) else None


def read_documents_version(path: Path) -> str | None:
    """#143 の形式の文書ファイルから版を読む。内容と合っているかは、indexerが読むときに確かめる。"""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = body.get("documents_sha256") if isinstance(body, dict) else None
    valid = isinstance(version, str) and re.fullmatch(r"[0-9a-f]{64}", version)
    return version if valid else None


def begin_index(
    inputs: Inputs, files: list[tuple[str, str]], code: dict, args: argparse.Namespace
) -> None:
    environment = (inputs.services.get("indexer") or {}).get("environment") or {}
    path = record_path(args.indexes, environment.get("QDRANT_COLLECTION") or "")
    if path is None:
        raise ValueError("QDRANT_COLLECTION の名前を、索引の記録のファイル名にできません")
    embedding = inference_conditions(
        "embedding", environment.get("EMBEDDING_URL") or "", inputs, files
    )
    build = {
        "code": code,
        "chunk_size": environment.get("INDEXER_CHUNK_SIZE") or UNSET,
        "chunk_overlap": environment.get("INDEXER_CHUNK_OVERLAP") or UNSET,
        "embedding": embedding,
    }
    previous = read_record(path, args.volume).get("build")
    if isinstance(previous, dict):
        # indexerは内容が変わった文書だけを作り直すため、前の条件のチャンクが残る。
        mixed = [k for k, v in build.items() if previous.get(k) != v]
        if mixed:
            print(
                f"[注意] 同じ名前の索引を、違う条件（{', '.join(mixed)}）で更新します。"
                "前の条件のチャンクが残るため、評価結果ではこれらを「不明」とします。"
                "比べるときは QDRANT_COLLECTION を新しい名前にしてください",
                file=sys.stderr,
            )
        build.update(dict.fromkeys(mixed))
    record = {
        "complete": False,
        "volume": args.volume,
        "documents_sha256": read_documents_version(args.documents),
        "build": build,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def finish_index(inputs: Inputs, args: argparse.Namespace) -> None:
    environment = (inputs.services.get("indexer") or {}).get("environment") or {}
    path = record_path(args.indexes, environment.get("QDRANT_COLLECTION") or "")
    record = read_record(path, args.volume)
    if path is None or not record:
        raise ValueError("索引の記録がありません")
    record["complete"] = True
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def eval_conditions(
    inputs: Inputs, files: dict[str, list[tuple[str, str]]], code: dict, args: argparse.Namespace
) -> dict:
    """評価する相手（動いているコンテナ）の条件。staging.env は起動後に変わりうるため使わない。"""
    conditions: dict = {"code": {"eval": code}}
    if "qdrant" in inputs.containers:
        conditions["qdrant"] = image_conditions(inputs.containers["qdrant"], inputs.images)
    api = inputs.containers.get("api")
    if api is None:
        return conditions
    environment = _environment(api)
    labels = (api.get("Config") or {}).get("Labels") or {}
    conditions["code"]["api"] = parse_code(labels.get("chiken.code", ""))
    conditions["settings"] = {k: environment.get(k) or UNSET for k in API_SETTINGS}
    conditions["unrecorded_settings"] = sorted(
        k
        for k in environment
        if k.startswith(API_SETTING_PREFIXES)
        and k not in API_SETTINGS
        and k not in URL_KEYS.values()
    )
    conditions["inference"] = {
        name: inference_conditions(name, environment.get(key) or "", inputs, files.get(name, []))
        for name, key in URL_KEYS.items()
    }
    collection = environment.get("QDRANT_COLLECTION") or ""
    conditions["index"] = _drop_empty({"collection": collection})
    record = read_record(record_path(args.indexes, collection), args.volume)
    if record.get("complete"):
        build = _drop_empty(record.get("build") or {})
        conditions["code"]["indexer"] = build.pop("code", {})
        conditions["index"].update(build)
        conditions["documents"] = _drop_empty({"sha256": record.get("documents_sha256")})
    return conditions


def parse_model_files(text: str) -> dict[str, list[tuple[str, str]]]:
    """`<サービス> <sha256>  <パス>` の行。"""
    files: dict[str, list[tuple[str, str]]] = {}
    for service, digest, path in re.findall(r"^(\w+) ([0-9a-f]{64}) [ *](.+)$", text, re.M):
        files.setdefault(service, []).append((digest, path))
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="評価結果に残す実験条件を集める")
    parser.add_argument("command", choices=["index-begin", "index-done", "eval"])
    parser.add_argument("--indexes", type=Path, required=True, help="索引の記録を置くフォルダ")
    parser.add_argument("--code", default="", help="<コミット> clean|dirty")
    parser.add_argument("--volume", default="", help="QdrantのVolumeの作成日時")
    parser.add_argument("--model-files", default="", help="モデルファイルのハッシュの一覧")
    parser.add_argument("--documents", type=Path, help="索引に使う文書ファイル")
    args = parser.parse_args(argv)

    inputs = Inputs(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    files = parse_model_files(args.model_files)
    code = parse_code(args.code)
    try:
        if args.command == "index-begin":
            begin_index(inputs, files.get("embedding", []), code, args)
        elif args.command == "index-done":
            finish_index(inputs, args)
        else:
            print(json.dumps(eval_conditions(inputs, files, code, args)))
    except (OSError, ValueError) as exc:
        print(f"[条件の記録] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
