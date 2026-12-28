from chiken_indexer import hashing


def content_hash(title, url, text, chunk_size=1000, chunk_overlap=100):
    return hashing.content_hash(title, url, text, chunk_size, chunk_overlap)


def test_same_content_same_hash():
    assert content_hash("t", "/u", "hello") == content_hash("t", "/u", "hello")


def test_each_field_changes_hash():
    base = content_hash("t", "/u", "hello")
    assert content_hash("t2", "/u", "hello") != base
    assert content_hash("t", "/u2", "hello") != base
    assert content_hash("t", "/u", "world") != base


def test_field_boundaries_are_unambiguous():
    assert content_hash("ab", "c", "") != content_hash("a", "bc", "")


def test_hash_is_hex_sha256_length():
    h = content_hash("題名", "/u", "本文")
    assert len(h) == 64
    int(h, 16)  # raises ValueError if not hex


def test_index_settings_change_hash(monkeypatch):
    base = content_hash("t", "/u", "hello")
    assert content_hash("t", "/u", "hello", chunk_size=500) != base
    assert content_hash("t", "/u", "hello", chunk_overlap=50) != base
    monkeypatch.setattr(hashing, "INDEX_FORMAT_VERSION", hashing.INDEX_FORMAT_VERSION + 1)
    assert content_hash("t", "/u", "hello") != base
