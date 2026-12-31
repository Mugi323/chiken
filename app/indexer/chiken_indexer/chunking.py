"""Chunking方針の初期実装（design書5.3節はたたき台未確定のため本実装で最初の方針を定める）。

段落（空行区切り）をなるべく壊さずにまとめ、chunk_size文字を目安に分割する。
長い段落は行の区切りで分け、1行だけで長すぎる場合に限り文字数で切る。
チャンク間には前の末尾をoverlap文字まで重ねて、チャンク境界での文脈欠落を緩和する。
重ねる部分も行の先頭から取る。表の行などが途中から始まると、欠けた内容（「1月末」の「末」だけなど）が
AI回答の根拠に渡り、誤った回答につながる（Issue #140）。
Recall評価（後続Issue）の結果次第でパラメータや分割単位を見直す前提の初期実装。
"""

from dataclasses import dataclass

_PARAGRAPH = "\n\n"


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 100) -> list[Chunk]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be in [0, chunk_size)")

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        return []

    # 各チャンクの「新規部分」の目標文字数。前チャンクから重ねる分（区切りの改行を含めて
    # overlap文字まで）を足してもchunk_sizeを超えないよう、あらかじめ差し引いておく。
    core_size = chunk_size - overlap

    # (前のチャンクとの区切り, 本文)
    cores: list[tuple[str, str]] = []
    for para in paragraphs:
        for i, (separator, piece) in enumerate(_split_paragraph(para, core_size)):
            if i == 0:
                separator = _PARAGRAPH
            if cores and len(cores[-1][1]) + len(separator) + len(piece) <= core_size:
                cores[-1] = (cores[-1][0], f"{cores[-1][1]}{separator}{piece}")
            else:
                cores.append((separator, piece))

    chunks = [Chunk(index=0, text=cores[0][1])]
    for i in range(1, len(cores)):
        separator, piece = cores[i]
        tail = _tail(cores[i - 1][1], overlap - len(separator), whole_lines=separator != "")
        chunks.append(Chunk(index=i, text=f"{tail}{separator}{piece}" if tail else piece))
    return chunks


def _split_paragraph(para: str, size: int) -> list[tuple[str, str]]:
    """段落を、(前との区切り, size文字以下の部分) に分ける。なるべく行の途中では切らない。"""
    if len(para) <= size:
        return [(_PARAGRAPH, para)]
    pieces: list[tuple[str, str]] = []
    for line in para.split("\n"):
        for start in range(0, max(len(line), 1), size):
            pieces.append(("" if start else "\n", line[start : start + size]))
    return pieces


def _tail(text: str, size: int, whole_lines: bool) -> str:
    """次のチャンクに重ねる末尾。表の行などが途中から始まらないよう、行の先頭から取る。"""
    if size <= 0:
        return ""
    if len(text) <= size:
        return text
    tail = text[-size:]
    if whole_lines and text[-size - 1] != "\n":
        _, _, tail = tail.partition("\n")
    return tail.strip("\n")
