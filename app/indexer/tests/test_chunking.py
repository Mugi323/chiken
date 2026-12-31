import pytest

from chiken_indexer.chunking import chunk_text


def test_empty_text_returns_no_chunks():
    assert chunk_text("") == []
    assert chunk_text("   \n\n   ") == []


def test_short_text_returns_single_chunk():
    chunks = chunk_text("これは短い文書です。", chunk_size=1000, overlap=100)
    assert len(chunks) == 1
    assert chunks[0].index == 0
    assert chunks[0].text == "これは短い文書です。"


def test_paragraphs_are_grouped_until_chunk_size():
    paragraphs = ["段落A" * 10, "段落B" * 10, "段落C" * 10]
    text = "\n\n".join(paragraphs)
    chunks = chunk_text(text, chunk_size=len(paragraphs[0]) + len(paragraphs[1]) + 4, overlap=0)
    assert len(chunks) >= 2
    assert "段落A" in chunks[0].text


def test_long_paragraph_is_hard_split():
    long_para = "あ" * 2500
    chunks = chunk_text(long_para, chunk_size=1000, overlap=100)
    assert len(chunks) >= 3
    for c in chunks:
        assert len(c.text) <= 1000


def test_overlap_shares_tail_with_previous_chunk():
    long_para = "".join(f"{i:04d}" for i in range(1000))
    chunks = chunk_text(long_para, chunk_size=200, overlap=50)
    assert len(chunks) >= 2
    prev_tail = chunks[0].text[-50:]
    assert chunks[1].text.startswith(prev_tail)


def test_chunk_indices_are_sequential():
    text = "\n\n".join(["段落" * 200 for _ in range(5)])
    chunks = chunk_text(text, chunk_size=300, overlap=30)
    assert [c.index for c in chunks] == list(range(len(chunks)))


@pytest.mark.parametrize("chunk_size,overlap", [(0, 0), (-1, 0), (100, 100), (100, 200)])
def test_invalid_parameters_raise(chunk_size, overlap):
    with pytest.raises(ValueError):
        chunk_text("text", chunk_size=chunk_size, overlap=overlap)


def _lines(count: int) -> list[str]:
    return [f"| {i}月末 | {'予定' * 5}{i} |" for i in range(count)]


def _body_lines(chunks) -> list[list[str]]:
    return [[line for line in c.text.split("\n") if line] for c in chunks]


def test_overlap_starts_at_line_start():
    # 表の行が途中から始まると、「1月末」が「末」だけになって誤読される（Issue #140）。
    table, after = _lines(7), "後の段落" * 10
    chunks = chunk_text("\n".join(table) + "\n\n" + after, chunk_size=200, overlap=45)
    assert len(chunks) == 2
    # 45文字に収まる最後の2行だけを重ね、次の段落との間には元の区切りを残す。
    assert chunks[1].text == f"{table[-2]}\n{table[-1]}\n\n{after}"


def test_long_paragraph_is_split_at_line_breaks():
    lines = _lines(40)
    chunks = chunk_text("\n".join(lines), chunk_size=200, overlap=40)
    assert len(chunks) > 1
    assert all(len(c.text) <= 200 for c in chunks)
    body = _body_lines(chunks)
    assert all(line in lines for chunk in body for line in chunk)
    assert {line for chunk in body for line in chunk} == set(lines)


def test_no_overlap_when_last_line_is_longer_than_overlap():
    first, second = "あ" * 80, "い" * 80
    chunks = chunk_text(f"{first}\n\n{second}", chunk_size=100, overlap=20)
    assert [c.text for c in chunks] == [first, second]
