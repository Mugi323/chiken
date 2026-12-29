from chiken_indexer.store import point_id


def test_point_id_is_deterministic():
    assert point_id("doc-1", 0) == point_id("doc-1", 0)


def test_point_id_differs_by_chunk_index():
    assert point_id("doc-1", 0) != point_id("doc-1", 1)


def test_point_id_differs_by_document():
    assert point_id("doc-1", 0) != point_id("doc-2", 0)


def test_point_id_is_valid_uuid_string():
    import uuid

    pid = point_id("doc-1", 0)
    uuid.UUID(pid)  # raises ValueError if not a valid UUID


# --- collectionの作成と、Keyword検索用の本文 ---

from types import SimpleNamespace  # noqa: E402

from chiken_indexer.store import QdrantStore  # noqa: E402


class _FakeQdrant:
    def __init__(self, collections=()):
        self.collections = list(collections)
        self.created_collections = []
        self.upserted = []

    def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in self.collections])

    def create_collection(self, collection_name, vectors_config):
        self.created_collections.append(collection_name)
        self.collections.append(collection_name)

    def upsert(self, collection_name, points):
        self.upserted.extend(points)

    def delete(self, collection_name, points_selector):
        pass


def _store(fake: _FakeQdrant) -> QdrantStore:
    store = QdrantStore.__new__(QdrantStore)
    store._client = fake
    store._collection = "col"
    store._vector_size = 4
    return store


def test_ensure_collection_creates_only_when_missing():
    fake = _FakeQdrant()
    _store(fake).ensure_collection()
    _store(fake).ensure_collection()
    assert fake.created_collections == ["col"]


def test_replace_document_stores_original_and_normalized_text():
    fake = _FakeQdrant()
    _store(fake).replace_document(
        document_id="d",
        collection_id="c",
        title="ＧＰＵの予約",
        url="u",
        content_hash="h",
        updated_at="",
        chunks=["ＰＣＲとｻｰﾊﾞ"],
        vectors=[[0.1]],
    )
    [point] = fake.upserted
    assert point.payload["text"] == "ＰＣＲとｻｰﾊﾞ"
    assert point.payload["text_normalized"] == "gpuの予約\n\npcrとサーバ"
