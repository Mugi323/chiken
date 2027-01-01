"""文書の書き出しと、書き出した文書からの索引作りのテスト。"""

import json

import httpx
import pytest
import respx
from qdrant_client import QdrantClient

from chiken_indexer import document_file, main
from chiken_indexer.document_file import DocumentFile, DocumentFileError, export_documents
from chiken_indexer.outline_client import OutlineClient
from chiken_indexer.store import QdrantStore

OUTLINE = "http://outline.test"


def item(doc_id, collection="c1", text="本文", **extra):
    return {
        "id": doc_id,
        "collectionId": collection,
        "title": f"題名{doc_id}",
        "text": text,
        "url": f"/doc/{doc_id}",
        "updatedAt": "2026-01-01T00:00:00Z",
        "publishedAt": "2026-01-01T00:00:00Z",
        **extra,
    }


def mock_outline(router, documents):
    """documents.list は、指定されたCollectionの文書だけを返す。"""
    collections = [
        {"id": "c1", "name": "公開", "permission": "read"},
        {"id": "c2", "name": "編集可", "permission": "read_write"},
        {"id": "secret", "name": "招待制", "permission": None},
    ]

    def list_documents(request):
        collection_id = json.loads(request.content)["collectionId"]
        data = [d for d in documents if d["collectionId"] == collection_id]
        return httpx.Response(200, json={"ok": True, "data": data})

    router.post(f"{OUTLINE}/api/collections.list").mock(
        return_value=httpx.Response(200, json={"ok": True, "data": collections})
    )
    router.post(f"{OUTLINE}/api/documents.list").mock(side_effect=list_documents)


DOCUMENTS = [
    item("b", text="段落1\n\n" + "あ" * 30 + "\n\n```\ncode\n```"),
    item("a", collection="c2", text="短い本文"),
]


@pytest.fixture
def router():
    with respx.mock(assert_all_called=False) as router:
        mock_outline(router, DOCUMENTS)
        yield router


def export(path):
    with OutlineClient(OUTLINE, "token") as outline:
        return export_documents(outline, path)


def test_export_and_load_round_trip(router, tmp_path):
    path = tmp_path / "docs.json"
    exported = export(path)
    loaded = DocumentFile.load(path)
    assert loaded == exported
    assert [d.id for d in loaded.documents] == ["a", "b"]
    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["document_count"] == 2
    assert body["documents_sha256"] == loaded.version
    assert body["exported_at"]


def test_export_excludes_non_public_documents(tmp_path):
    hidden = [
        item("draft", publishedAt=None),
        item("archived", archivedAt="2026-01-02T00:00:00Z"),
        item("deleted", deletedAt="2026-01-02T00:00:00Z"),
        item("invited", collection="secret"),
    ]
    with respx.mock() as router:
        mock_outline(router, [*DOCUMENTS, *hidden])
        export(tmp_path / "docs.json")
    text = (tmp_path / "docs.json").read_text(encoding="utf-8")
    assert {d["id"] for d in json.loads(text)["documents"]} == {"a", "b"}
    assert not any(d["id"] in text for d in hidden)


def test_version_ignores_order_but_detects_content(tmp_path):
    versions = []
    changed = [DOCUMENTS[0], {**DOCUMENTS[1], "text": "変更"}]
    for i, documents in enumerate([DOCUMENTS, DOCUMENTS[::-1], changed]):
        with respx.mock() as router:
            mock_outline(router, documents)
            versions.append(export(tmp_path / f"{i}.json").version)
    assert versions[0] == versions[1] != versions[2]


@pytest.mark.parametrize("documents", [[], [item("a"), item("a")]])
def test_export_rejects_empty_or_duplicated(documents, tmp_path):
    with respx.mock() as router:
        mock_outline(router, documents)
        with pytest.raises(DocumentFileError):
            export(tmp_path / "docs.json")
    assert list(tmp_path.iterdir()) == []


def test_export_command_reports_failure_and_never_overwrites(router, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OUTLINE_INTERNAL_URL", OUTLINE)
    monkeypatch.setenv("OUTLINE_API_TOKEN", "token")
    path = tmp_path / "docs.json"
    assert document_file.main([str(path)]) == 0
    assert "文書: 2件" in capsys.readouterr().out
    before = path.read_bytes()
    with pytest.raises(SystemExit):
        document_file.main([str(path)])
    assert path.read_bytes() == before

    router.post(f"{OUTLINE}/api/documents.list").mock(return_value=httpx.Response(500))
    assert document_file.main([str(tmp_path / "other.json")]) == 1
    assert not (tmp_path / "other.json").exists()


def _edit(body, **changes):
    return json.dumps({**body, **changes}, ensure_ascii=False)


@pytest.mark.parametrize(
    "broken",
    [
        lambda body: "",
        lambda body: "[]",
        lambda body: _edit(body)[:-20],
        lambda body: _edit(body, format=99),
        lambda body: _edit(body, documents=[]),
        lambda body: _edit(body, documents=body["documents"][:1]),
        lambda body: _edit(body, documents=[{"id": "a"}]),
        lambda body: _edit(body, documents=[{**body["documents"][0], "text": None}]),
        lambda body: _edit(body, documents=None),
    ],
)
def test_broken_file_is_rejected_before_touching_the_index(
    broken, router, tmp_path, indexer_env, qdrant
):
    path = tmp_path / "docs.json"
    export(path)
    assert main.main(["--documents-file", str(path)]) == 0
    before = points(qdrant)

    path.write_text(broken(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
    with pytest.raises(DocumentFileError):
        main.main(["--documents-file", str(path)])
    assert points(qdrant) == before


# --- 索引作り ---


class FakeEmbedding:
    fail = False

    def __init__(self, url):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def embed(self, texts):
        if self.fail:
            raise RuntimeError("embedding failed")
        return [[float(len(t)), 1.0] for t in texts]


@pytest.fixture
def qdrant(monkeypatch):
    client = QdrantClient(":memory:")

    def make_store(url, api_key, collection, vector_size):
        store = QdrantStore.__new__(QdrantStore)
        store._client, store._collection, store._vector_size = client, collection, 2
        return store

    monkeypatch.setattr(main, "QdrantStore", make_store)
    monkeypatch.setattr(main, "EmbeddingClient", FakeEmbedding)
    return client


@pytest.fixture
def indexer_env(monkeypatch):
    monkeypatch.setenv("URL", "https://k.test")
    monkeypatch.setenv("QDRANT_API_KEY", "key")
    monkeypatch.setenv("QDRANT_COLLECTION", "eval")
    monkeypatch.setenv("INDEXER_CHUNK_SIZE", "20")
    monkeypatch.setenv("INDEXER_CHUNK_OVERLAP", "5")
    monkeypatch.setenv("OUTLINE_INTERNAL_URL", OUTLINE)
    monkeypatch.delenv("OUTLINE_API_TOKEN", raising=False)
    return monkeypatch


def points(client, collection="eval"):
    found, _ = client.scroll(collection, limit=1000, with_payload=True, with_vectors=True)
    return sorted((str(p.id), p.payload, p.vector) for p in found)


def test_file_and_outline_build_the_same_index(router, tmp_path, indexer_env, qdrant):
    path = tmp_path / "docs.json"
    export(path)
    assert main.main(["--documents-file", str(path)]) == 0

    indexer_env.setenv("QDRANT_COLLECTION", "from_outline")
    indexer_env.setenv("OUTLINE_API_TOKEN", "token")
    assert main.main(["--once"]) == 0

    from_file = points(qdrant)
    assert len(from_file) > 2
    assert from_file == points(qdrant, "from_outline")


def test_failed_document_is_reported_by_exit_code(router, tmp_path, indexer_env, qdrant):
    path = tmp_path / "docs.json"
    export(path)
    indexer_env.setattr(FakeEmbedding, "fail", True)
    assert main.main(["--documents-file", str(path)]) == 1


@pytest.mark.parametrize("name", [None, "", "chiken_documents"])
def test_file_is_not_indexed_into_the_default_collection(
    name, router, tmp_path, indexer_env, qdrant
):
    path = tmp_path / "docs.json"
    export(path)
    if name is None:
        indexer_env.delenv("QDRANT_COLLECTION")
    else:
        indexer_env.setenv("QDRANT_COLLECTION", name)
    with pytest.raises(SystemExit) as exc:
        main.main(["--documents-file", str(path)])
    assert exc.value.code != 0
    assert qdrant.get_collections().collections == []


def test_without_arguments_it_keeps_running(router, indexer_env, qdrant):
    """引数なし（本番の起動方法）では、失敗しても止まらず、間隔を空けて繰り返す。"""

    class Stop(Exception):
        pass

    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 1:
            FakeEmbedding.fail = False
        if len(waits) == 2:
            raise Stop

    indexer_env.setenv("OUTLINE_API_TOKEN", "token")
    indexer_env.setenv("INDEXER_INTERVAL_SECONDS", "7")
    indexer_env.setattr(FakeEmbedding, "fail", True)
    indexer_env.setattr(main.time, "sleep", sleep)
    with pytest.raises(Stop):
        main.main([])
    assert waits == [7, 7]
    assert {p[1]["document_id"] for p in points(qdrant)} == {"a", "b"}
