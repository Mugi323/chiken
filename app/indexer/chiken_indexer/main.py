"""chiken-indexer エントリポイント。

一定間隔（INDEXER_INTERVAL_SECONDS）でOutlineの「全員閲覧可Collection」内の公開済み
文書を取得し、変更があったものだけEmbeddingしてQdrantへ格納する（design書5.1節）。
"""

from __future__ import annotations

import logging
import os
import time

from .chunking import chunk_text
from .embedding_client import EmbeddingClient
from .hashing import content_hash
from .outline_client import OutlineClient, OutlineDocument
from .store import QdrantStore

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s")
logger = logging.getLogger("chiken-indexer")

# Qwen3-Embedding-0.6Bの出力次元数（design書4.4節）。
EMBEDDING_VECTOR_SIZE = 1024


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(f"環境変数が未設定です: {name}")
    return value or ""


def embedding_text(title: str, chunk: str) -> str:
    """Embeddingに渡す文章。

    題名にしか書かれていない語（装置名・手順名など）でも見つかるよう、どのチャンクにも題名を付ける。
    """
    return f"{title}\n\n{chunk}" if title else chunk


def index_document(
    document: OutlineDocument,
    embedding: EmbeddingClient,
    store: QdrantStore,
    public_url: str,
    chunk_size: int,
    chunk_overlap: int,
) -> None:
    """文書か索引の作り方に変更があったときだけEmbeddingし、索引を入れ替える。"""
    url = f"{public_url.rstrip('/')}{document.url}"
    doc_hash = content_hash(document.title, url, document.text, chunk_size, chunk_overlap)
    if store.is_up_to_date(document.id, doc_hash):
        return

    chunks = [c.text for c in chunk_text(document.text, chunk_size, chunk_overlap)]
    if not chunks:
        store.delete_document(document.id)
        return

    # Embeddingが成功してから索引に触れる（失敗しても古い索引で検索できるように）。
    # 題名を付けるのはEmbeddingだけ。索引に保存する本文は、画面の抜粋に使うためそのままにする。
    vectors = embedding.embed([embedding_text(document.title, c) for c in chunks])
    store.replace_document(
        document_id=document.id,
        collection_id=document.collection_id,
        title=document.title,
        url=url,
        content_hash=doc_hash,
        updated_at=document.updated_at,
        chunks=chunks,
        vectors=vectors,
    )
    logger.info(
        "索引更新: document_id=%s title=%r chunks=%d", document.id, document.title, len(chunks)
    )


def run_once(
    outline: OutlineClient,
    embedding: EmbeddingClient,
    store: QdrantStore,
    public_url: str,
    chunk_size: int,
    chunk_overlap: int,
) -> int:
    """索引化を1サイクル実行し、失敗した件数を返す。"""
    store.ensure_collection()

    # 先に全文書の一覧を取り終える。途中で失敗した場合は例外でサイクルを中断し、
    # 取得できなかっただけの文書を「削除済み」と誤認して索引から消さないようにする。
    collections = outline.list_public_collections()
    logger.info("索引対象Collection数: %d", len(collections))
    documents = [
        document
        for collection in collections
        for document in outline.iter_published_documents(collection.id)
    ]

    failures = 0

    # 非公開化・削除された文書が検索に残らないよう、Embeddingの成否に左右されない先頭で消す。
    for doc_id in store.known_document_ids() - {d.id for d in documents}:
        try:
            store.delete_document(doc_id)
            logger.info("索引から削除（Outline側で非公開化/削除/アーカイブ済み）: %s", doc_id)
        except Exception:
            failures += 1
            logger.exception("索引からの削除に失敗しました: document_id=%s", doc_id)

    for document in documents:
        try:
            index_document(document, embedding, store, public_url, chunk_size, chunk_overlap)
        except Exception:
            failures += 1
            logger.exception(
                "索引更新に失敗しました。次の文書へ進みます: document_id=%s title=%r",
                document.id,
                document.title,
            )

    return failures


def main() -> None:
    outline_url = _env("OUTLINE_INTERNAL_URL", "http://outline:3000")
    outline_token = _env("OUTLINE_API_TOKEN", required=True)
    public_url = _env("URL", required=True)
    embedding_url = _env("EMBEDDING_URL", "http://embedding:80")
    qdrant_url = _env("QDRANT_URL", "http://qdrant:6333")
    qdrant_api_key = _env("QDRANT_API_KEY", required=True)
    qdrant_collection = _env("QDRANT_COLLECTION", "chiken_documents")
    interval = int(_env("INDEXER_INTERVAL_SECONDS", "600"))
    chunk_size = int(_env("INDEXER_CHUNK_SIZE", "1000"))
    chunk_overlap = int(_env("INDEXER_CHUNK_OVERLAP", "100"))

    store = QdrantStore(qdrant_url, qdrant_api_key, qdrant_collection, EMBEDDING_VECTOR_SIZE)

    while True:
        try:
            with OutlineClient(outline_url, outline_token) as outline, EmbeddingClient(
                embedding_url
            ) as embedding:
                failures = run_once(
                    outline, embedding, store, public_url, chunk_size, chunk_overlap
                )
            if failures:
                logger.warning(
                    "索引化サイクル完了（失敗%d件、次回再試行）。次回まで%d秒待機します",
                    failures,
                    interval,
                )
            else:
                logger.info("索引化サイクル完了。次回まで%d秒待機します", interval)
        except Exception:
            logger.exception("索引化サイクルでエラーが発生しました。次回サイクルで再試行します")
        time.sleep(interval)


if __name__ == "__main__":
    main()
