"""text-embeddings-inference (TEI) クライアント。"""

from __future__ import annotations

import httpx

# TEIが1リクエストで受け付ける入力数の上限（--max-client-batch-size の既定値）。
MAX_BATCH_SIZE = 32


class EmbeddingClient:
    def __init__(self, base_url: str, timeout: float = 120.0) -> None:
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> EmbeddingClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def embed(self, texts: list[str]) -> list[list[float]]:
        """textsをMAX_BATCH_SIZE件ずつに分けて送り、同じ順序でベクトルを返す。"""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_BATCH_SIZE):
            vectors.extend(self._embed_batch(texts[start : start + MAX_BATCH_SIZE]))
        return vectors

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.post("/embed", json={"inputs": texts, "truncate": True})
        resp.raise_for_status()
        vectors = resp.json()
        if len(vectors) != len(texts):
            raise RuntimeError(
                f"embedding count mismatch: sent {len(texts)} texts, got {len(vectors)} vectors"
            )
        return vectors
