"""評価結果に残す実験条件（Issue #145）。

条件は検証用のスクリプト（app/scripts/staging.sh）が集め、環境変数 CHIKEN_EVAL_CONDITIONS で渡す。
ここでは、決めた項目だけを取り込み、分からない項目を「不明」で埋め、前回の条件と比べる。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

ENV_NAME = "CHIKEN_EVAL_CONDITIONS"
UNKNOWN = "不明"
UNSET = "未設定"

# 値を保存する設定。app/staging/conditions.py の API_SETTINGS と同じにする。
SETTINGS = (
    "API_SEARCH_DEFAULT_LIMIT",
    "API_SEARCH_MAX_LIMIT",
    "API_HYBRID_CANDIDATES",
    "LLM_MAX_TOKENS",
    "LLM_TIMEOUT_SECONDS",
    "RAG_TOP_K",
    "RAG_MIN_RERANK_SCORE",
    "RAG_HISTORY_MESSAGES",
)
_CODE = {"commit": None, "dirty": None}
_IMAGE = {"name": None, "digest": None}
_SERVICE = {
    "placement": None,
    "image": _IMAGE,
    "model": {"name": None, "revision": None, "file": None, "sha256": None, "quantization": None},
    "settings": None,
    # 値を保存しない引数や環境変数の名前。
    "unrecorded": None,
}
# 保存する項目の一覧。ここにない項目は、渡されても保存しない。
_TEMPLATE: dict[str, Any] = {
    "code": {"api": _CODE, "indexer": _CODE, "eval": _CODE},
    "documents": {"sha256": None},
    "index": {
        "collection": None,
        "chunks": None,
        "chunk_size": None,
        "chunk_overlap": None,
        "embedding": _SERVICE,
    },
    "qdrant": _IMAGE,
    "inference": {"embedding": _SERVICE, "reranker": _SERVICE, "llm": _SERVICE},
    "settings": dict.fromkeys(SETTINGS),
    "unrecorded_settings": None,
}


def normalize(raw: Any, template: Mapping[str, Any] = _TEMPLATE) -> dict[str, Any]:
    """決めた項目だけを残し、ないものは「不明」にする。"""
    raw = raw if isinstance(raw, dict) else {}
    result: dict[str, Any] = {}
    for key, child in template.items():
        value = raw.get(key)
        if child is not None:
            result[key] = normalize(value, child)
        else:
            result[key] = UNKNOWN if value is None or value == "" else value
    return result


def collect(environ: Mapping[str, str] = os.environ) -> dict[str, Any]:
    """渡された条件に、評価ツールから調べられるものを足す。調べられなくても評価は続ける。"""
    try:
        raw = json.loads(environ.get(ENV_NAME) or "{}")
    except ValueError:
        raw = {}
    conditions = normalize(raw)
    collection = conditions["index"]["collection"]
    if collection != UNKNOWN:
        chunks = _count_chunks(environ, collection)
        conditions["index"]["chunks"] = UNKNOWN if chunks is None else chunks
    embedding = conditions["inference"]["embedding"]
    if embedding["placement"] == "独立" and embedding["model"]["quantization"] == UNKNOWN:
        embedding["model"]["quantization"] = _embedding_dtype(environ) or UNKNOWN
    return conditions


def _count_chunks(environ: Mapping[str, str], collection: str) -> int | None:
    try:
        resp = httpx.post(
            f"{environ.get('QDRANT_URL', '')}/collections/{collection}/points/count",
            headers={"api-key": environ.get("QDRANT_API_KEY", "")},
            json={"exact": True},
            timeout=30.0,
        )
        resp.raise_for_status()
        return int(resp.json()["result"]["count"])
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
        return None


def _embedding_dtype(environ: Mapping[str, str]) -> str | None:
    """Embedding（TEI）は起動引数に精度を書いていないため、動いているサーバに聞く。"""
    try:
        resp = httpx.get(f"{environ.get('EMBEDDING_URL', '')}/info", timeout=10.0)
        resp.raise_for_status()
        dtype = resp.json()["model_dtype"]
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
        return None
    return dtype if isinstance(dtype, str) else None


# --- 前回の条件との比較 ---


@dataclass(frozen=True)
class ConditionDiff:
    # (項目, 前回, 今回)
    changed: list[tuple[str, Any, Any]] = field(default_factory=list)
    # どちらかが不明で、同じかどうか分からない項目。
    unknown: list[str] = field(default_factory=list)

    @property
    def factors(self) -> list[str]:
        """変えた条件の数え方。1つの変更で一緒に変わる項目は、1つにまとめる。"""
        return list(dict.fromkeys(f for name, _, _ in self.changed if (f := _factor(name))))

    @property
    def unknown_groups(self) -> list[str]:
        """不明な項目を、表示用にまとめたもの。"""
        groups = (_factor(name) or name for name in self.unknown)
        return list(dict.fromkeys(re.sub(r"\.settings\..*", ".settings", g) for g in groups))


def _factor(name: str) -> str | None:
    if name in ("index.collection", "index.chunks"):
        # 索引を作り直した結果として変わるもの。それだけでは条件の変更に数えない。
        return None
    section, _, rest = name.partition(".")
    if section in ("code", "documents", "qdrant"):
        return section
    # Embeddingを変えると索引も作り直すため、両方の違いを1つに数える。
    name = name.removeprefix("index.") if rest.startswith("embedding.") else name
    parts = name.removeprefix("inference.").split(".")
    if len(parts) > 1 and parts[1] in ("model", "image"):
        return ".".join(parts[:2])
    return ".".join(parts)


def _flatten(conditions: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in conditions.items():
        if isinstance(value, dict) and value:
            flat |= _flatten(value, f"{prefix}{key}.")
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def is_recorded(conditions: Any) -> bool:
    """実験条件が1つでも残っているか。以前の形式の結果や、条件を渡さない評価では False。"""
    return any(v != UNKNOWN for v in _flatten(normalize(conditions)).values())


def compare_conditions(before: Any, after: Any) -> ConditionDiff:
    """normalizeした条件どうしを比べる。"""
    old, new = _flatten(normalize(before)), _flatten(normalize(after))
    diff = ConditionDiff()
    for name in dict.fromkeys([*old, *new]):
        a, b = (_lookup(flat, name) for flat in (old, new))
        if a is None or b is None:
            # 設定全体（settings）の行。両方にあれば、中の項目ごとに比べる。
            if UNKNOWN in (a, b):
                diff.unknown.append(name)
        elif UNKNOWN in (a, b):
            diff.unknown.append(name)
        elif a != b:
            diff.changed.append((name, a, b))
        elif a and name.rpartition(".")[2] in ("unrecorded", "unrecorded_settings", "dirty"):
            # 名前や「変更あり」が同じでも、中身が同じとは限らない。
            diff.unknown.append(name)
    return diff


def _lookup(flat: dict[str, Any], name: str) -> Any:
    if name in flat:
        return None if flat[name] == {} else flat[name]
    parent, _, _ = name.rpartition(".")
    if name.endswith(".settings"):
        return None
    # 起動引数は、あるものだけが並ぶ。片方にしかなければ、もう片方では指定していない。
    return UNKNOWN if flat.get(parent) == UNKNOWN else UNSET
