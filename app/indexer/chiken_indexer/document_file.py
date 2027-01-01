"""評価用に固定した文書の書き出しと読み込み（Issue #143）。

Outlineから、indexerと同じ条件（全員閲覧可Collectionの公開済み文書）で文書を取り出し、
1つのJSONファイルに保存する。何度でも同じ文書から索引を作れるようにするためのもので、
ファイルには研究室の文書がそのまま入る。リポジトリの外に置くこと。

    python -m chiken_indexer.document_file <書き出し先>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path

from .outline_client import OutlineClient, OutlineCollection, OutlineDocument

logger = logging.getLogger("chiken-indexer")

FILE_FORMAT = 1
_FIELDS = tuple(f.name for f in fields(OutlineDocument))


class DocumentFileError(Exception):
    """文書ファイルを作れない、または読めない。"""


def documents_hash(documents: Sequence[OutlineDocument]) -> str:
    """文書の版。書き出した日時や並び順には左右されず、内容が同じなら同じ値になる。"""
    rows = [asdict(d) for d in sorted(documents, key=lambda d: d.id)]
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate(documents: Sequence[OutlineDocument]) -> None:
    # 空の文書一覧で索引を作ると、既存の索引がすべて消えるため拒否する。
    if not documents:
        raise DocumentFileError("文書が1件もありません")
    for d in documents:
        if not all(isinstance(getattr(d, name), str) for name in _FIELDS):
            raise DocumentFileError(f"文書の項目が文字列ではありません: document_id={d.id}")
        if not d.id or not d.collection_id or not d.url:
            raise DocumentFileError(f"文書のID・Collection・URLが空です: document_id={d.id}")
    if len({d.id for d in documents}) != len(documents):
        # 一覧の取得中に文書が更新されると、ページの境目がずれて重複や漏れが起きる。
        raise DocumentFileError("同じ文書が重複しています。書き出しをやり直してください")


def export_documents(outline: OutlineClient, path: Path) -> DocumentFile:
    """公開済み文書をpathに書き出す。既にあるファイルには上書きしない。"""
    documents = sorted(
        (
            document
            for collection in outline.list_public_collections()
            for document in outline.iter_published_documents(collection.id)
        ),
        key=lambda d: d.id,
    )
    _validate(documents)
    result = DocumentFile(documents, documents_hash(documents))
    body = {
        "format": FILE_FORMAT,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "document_count": len(documents),
        "documents_sha256": result.version,
        "documents": [asdict(d) for d in documents],
    }
    text = json.dumps(body, ensure_ascii=False, indent=2) + "\n"
    # 研究室の文書が入るため、書き出した本人だけが読めるようにする。
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return result


@dataclass(frozen=True)
class DocumentFile:
    """書き出した文書。OutlineClientの代わりにrun_onceへ渡せる。"""

    documents: Sequence[OutlineDocument]
    version: str

    @classmethod
    def load(cls, path: Path) -> DocumentFile:
        """ファイルを読む。壊れている・途中で切れている・書き換えられている場合はエラーにする。"""
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DocumentFileError(f"文書ファイルを読めません: {path}: {exc}") from exc
        if not isinstance(body, dict) or body.get("format") != FILE_FORMAT:
            raise DocumentFileError(f"対応していない形式の文書ファイルです: {path}")
        try:
            documents = [OutlineDocument(**row) for row in body["documents"]]
        except (KeyError, TypeError) as exc:
            raise DocumentFileError(f"文書の項目が正しくありません: {path}") from exc
        _validate(documents)
        version = documents_hash(documents)
        if version != body.get("documents_sha256"):
            raise DocumentFileError(f"文書の内容が、書き出したときと違います: {path}")
        return cls(documents, version)

    def list_public_collections(self) -> list[OutlineCollection]:
        # 書き出すときに全員閲覧可のものだけに絞っている。
        ids = sorted({d.collection_id for d in self.documents})
        return [OutlineCollection(id=i, name="", permission="read") for i in ids]

    def iter_published_documents(self, collection_id: str) -> Iterator[OutlineDocument]:
        return (d for d in self.documents if d.collection_id == collection_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="評価用に、Outlineの公開済み文書を書き出す")
    parser.add_argument("output", type=Path, help="書き出し先のJSONファイル（上書きはしない）")
    args = parser.parse_args(argv)
    token = os.environ.get("OUTLINE_API_TOKEN")
    if not token:
        parser.error("環境変数が未設定です: OUTLINE_API_TOKEN")
    if args.output.exists():
        parser.error(f"書き出し先のファイルが既にあります: {args.output}")

    url = os.environ.get("OUTLINE_INTERNAL_URL") or "http://outline:3000"
    try:
        with OutlineClient(url, token) as outline:
            result = export_documents(outline, args.output)
    except Exception:
        logger.exception("文書の書き出しに失敗しました")
        return 1
    print(f"書き出しました: {args.output}")
    print(f"文書: {len(result.documents)}件")
    print(f"文書の版: {result.version}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s")
    sys.exit(main())
