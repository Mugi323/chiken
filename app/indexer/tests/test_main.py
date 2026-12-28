"""索引化サイクルのテスト。QdrantはクライアントのインメモリモードでQdrantStoreごと動かす。"""

import pytest
from qdrant_client import QdrantClient

from chiken_indexer.main import run_once
from chiken_indexer.outline_client import OutlineCollection, OutlineDocument
from chiken_indexer.store import QdrantStore


class FakeOutline:
    def __init__(self, documents):
        self.documents = documents
        self.list_error = False

    def list_public_collections(self):
        return [OutlineCollection("col-1", "公開", "read")]

    def iter_published_documents(self, collection_id):
        yield from self.documents
        if self.list_error:
            raise RuntimeError("outline down")


class FakeEmbedding:
    def __init__(self):
        self.fail_on = None
        self.calls = 0
        self.texts = []

    def embed(self, texts):
        self.calls += 1
        self.texts.extend(texts)
        if self.fail_on and any(self.fail_on in t for t in texts):
            raise RuntimeError("embedding failed")
        return [[1.0, 0.0] for _ in texts]


def doc(doc_id, text="本文", title="題名"):
    return OutlineDocument(doc_id, "col-1", title, text, f"/doc/{doc_id}", "2026-01-01")


@pytest.fixture
def store():
    store = QdrantStore.__new__(QdrantStore)
    store._client = QdrantClient(":memory:")
    store._collection = "test"
    store._vector_size = 2
    return store


def cycle(outline, embedding, store, chunk_size=10):
    return run_once(outline, embedding, store, "https://k.test/", chunk_size, 0)


def indexed(store, doc_id):
    points, _ = store._client.scroll("test", limit=1000, with_payload=True)
    payloads = [p.payload for p in points if p.payload["document_id"] == doc_id]
    return sorted(payloads, key=lambda p: p["chunk_index"])


def texts(store, doc_id):
    return [p["text"] for p in indexed(store, doc_id)]


def test_unchanged_document_is_not_embedded_again(store):
    outline, embedding = FakeOutline([doc("a")]), FakeEmbedding()
    assert cycle(outline, embedding, store) == 0
    assert cycle(outline, embedding, store) == 0
    assert embedding.calls == 1
    assert indexed(store, "a")[0]["url"] == "https://k.test/doc/a"


def test_chunk_setting_change_reindexes_unchanged_document(store):
    outline, embedding = FakeOutline([doc("a", "x" * 35)]), FakeEmbedding()
    cycle(outline, embedding, store)
    assert len(indexed(store, "a")) == 4
    cycle(outline, embedding, store, chunk_size=20)
    assert texts(store, "a") == ["x" * 20, "x" * 15]
    cycle(outline, embedding, store, chunk_size=20)
    assert embedding.calls == 2


def test_title_only_change_is_reflected(store):
    outline = FakeOutline([doc("a", title="旧")])
    cycle(outline, FakeEmbedding(), store)
    outline.documents = [doc("a", title="新")]
    cycle(outline, FakeEmbedding(), store)
    assert [p["title"] for p in indexed(store, "a")] == ["新"]


def test_title_is_embedded_with_every_chunk_but_not_stored_in_text(store):
    embedding = FakeEmbedding()
    cycle(FakeOutline([doc("a", "x" * 15, title="PCR手順")]), embedding, store)
    assert embedding.texts == ["PCR手順\n\n" + "x" * 10, "PCR手順\n\n" + "x" * 5]
    assert texts(store, "a") == ["x" * 10, "x" * 5]


def test_untitled_document_embeds_body_only(store):
    embedding = FakeEmbedding()
    cycle(FakeOutline([doc("a", title="")]), embedding, store)
    assert embedding.texts == ["本文"]


def test_shrunk_document_leaves_no_old_chunks(store):
    outline = FakeOutline([doc("a", "x" * 35)])
    cycle(outline, FakeEmbedding(), store)
    assert len(indexed(store, "a")) == 4
    outline.documents = [doc("a", "short")]
    cycle(outline, FakeEmbedding(), store)
    assert texts(store, "a") == ["short"]


def test_emptied_document_is_removed(store):
    outline = FakeOutline([doc("a")])
    cycle(outline, FakeEmbedding(), store)
    outline.documents = [doc("a", "")]
    assert cycle(outline, FakeEmbedding(), store) == 0
    assert indexed(store, "a") == []


def test_failed_document_keeps_old_index_and_others_continue(store):
    outline, embedding = FakeOutline([doc("a", "old"), doc("gone")]), FakeEmbedding()
    cycle(outline, embedding, store)

    outline.documents = [doc("a", "BAD"), doc("b", "new")]
    embedding.fail_on = "BAD"
    assert cycle(outline, embedding, store) == 1
    assert texts(store, "a") == ["old"]
    assert texts(store, "b") == ["new"]
    assert indexed(store, "gone") == []

    embedding.fail_on = None
    assert cycle(outline, embedding, store) == 0
    assert texts(store, "a") == ["BAD"]


def test_listing_failure_does_not_delete_anything(store):
    outline = FakeOutline([doc("a"), doc("b")])
    cycle(outline, FakeEmbedding(), store)
    outline.documents, outline.list_error = [doc("a")], True
    with pytest.raises(RuntimeError):
        cycle(outline, FakeEmbedding(), store)
    assert len(indexed(store, "b")) == 1


def test_interrupted_replacement_is_retried(store, monkeypatch):
    outline = FakeOutline([doc("a", "x" * 35)])
    cycle(outline, FakeEmbedding(), store)

    def fail(*args, **kwargs):
        raise RuntimeError("qdrant down")

    # 新しいチャンクの書き込み後、古いチャンクの削除だけが失敗した状態を作る。
    outline.documents = [doc("a", "short")]
    with monkeypatch.context() as m:
        m.setattr(store._client, "delete", fail)
        assert cycle(outline, FakeEmbedding(), store) == 1
    assert len(indexed(store, "a")) == 4

    assert cycle(outline, FakeEmbedding(), store) == 0
    assert texts(store, "a") == ["short"]


def test_failed_stale_deletion_does_not_stop_indexing(store, monkeypatch):
    outline = FakeOutline([doc("gone")])
    cycle(outline, FakeEmbedding(), store)
    outline.documents = [doc("b", "new")]

    def fail(doc_id):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(store, "delete_document", fail)
    assert cycle(outline, FakeEmbedding(), store) == 1
    assert texts(store, "b") == ["new"]
