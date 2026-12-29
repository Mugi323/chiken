"""Qdrantへの検索（Dense / Keyword / Hybrid）と、文書単位での重複排除。

Hybrid検索（Phase 4, design書5.2節）の流れ:
  Dense候補 + Keyword候補 → RRFで統合 → Rerankerで並べ替え
Keyword候補もSemantic Searchと同じQdrant索引から取るため、検索対象の範囲
（全員閲覧可Collectionのみ）はSemantic Searchと一致する。
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Protocol

from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels

logger = logging.getLogger("chiken-api")


@dataclass(frozen=True)
class SearchResult:
    document_id: str
    title: str
    url: str
    score: float
    snippet: str
    chunk_index: int


@dataclass(frozen=True)
class Chunk:
    """検索候補の1チャンク。scoreの意味は取得段階（Dense/Keyword/RRF/Rerank）で変わる。"""

    document_id: str
    title: str
    url: str
    chunk_index: int
    text: str
    score: float

    @property
    def key(self) -> tuple[str, int]:
        return (self.document_id, self.chunk_index)

    @property
    def titled_text(self) -> str:
        """タイトルを付けた本文。chiken-indexerが検索対象にする文章（store.py）と同じ形。"""
        return f"{self.title}\n\n{self.text}" if self.title else self.text


class _PointLike(Protocol):
    payload: dict[str, Any] | None


class _ScoredPointLike(_PointLike, Protocol):
    score: float


class Reranker(Protocol):
    def rerank(self, query: str, texts: list[str]) -> list[tuple[int, float]]: ...


def point_to_chunk(point: _PointLike, score: float) -> Chunk | None:
    payload = point.payload or {}
    document_id = payload.get("document_id")
    if not document_id:
        return None
    return Chunk(
        document_id=document_id,
        title=payload.get("title", ""),
        url=payload.get("url", ""),
        chunk_index=payload.get("chunk_index", 0),
        text=payload.get("text", ""),
        score=score,
    )


def dedupe_chunks(chunks: list[Chunk], limit: int) -> list[SearchResult]:
    """同一文書の複数チャンクがある場合、先に現れた（=スコアの高い）チャンクのみ残す。

    chunksはスコア降順に並んでいる前提。
    """
    seen: set[str] = set()
    results: list[SearchResult] = []
    for chunk in chunks:
        if chunk.document_id in seen:
            continue
        seen.add(chunk.document_id)
        results.append(
            SearchResult(
                document_id=chunk.document_id,
                title=chunk.title,
                url=chunk.url,
                score=chunk.score,
                snippet=chunk.text,
                chunk_index=chunk.chunk_index,
            )
        )
        if len(results) >= limit:
            break
    return results


def dedupe_by_document(hits: list[_ScoredPointLike], limit: int) -> list[SearchResult]:
    """Qdrantの検索結果（スコア降順）を文書単位で重複排除する。"""
    chunks = [c for hit in hits if (c := point_to_chunk(hit, hit.score)) is not None]
    return dedupe_chunks(chunks, limit)


# indexerが保存する、正規化済みのタイトルと本文
# （app/indexer/chiken_indexer/store.py の KEYWORD_FIELD）。
KEYWORD_FIELD = "text_normalized"


def normalize_text(text: str) -> str:
    """全角英数字・半角カタカナなどの違いと、英字の大文字小文字をそろえる。

    chiken-indexer（app/indexer/chiken_indexer/normalize.py）と同じ処理にそろえる。
    """
    return unicodedata.normalize("NFKC", text).lower()


# 漢字・カタカナ・英数字の連続をキーワードとして取り出す。ひらがなは助詞・活用語尾が
# 大半でキーワードになりにくいため対象外とする。
_KEYWORD_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._+\-/]*[A-Za-z0-9]"  # 英数字（型番・試薬名・コマンド等）
    r"|(?<![A-Za-z0-9])[A-Za-z][+#]{1,2}(?![A-Za-z0-9])"  # 記号で終わる語（C++・C#）
    r"|[ァ-ヺー]{2,}"  # カタカナ
    r"|[一-鿿々]{2,}"  # 漢字（々を含む）
)
# 1文字の漢字は「使い方」「動かない」のような語の一部であることが多い。後ろが助詞・記号・文末の
# ものだけを語とみなす（「落とす」「上がる」のように、助詞と同じ文字で始まる活用語尾は除く）。
_SINGLE_KANJI_PATTERN = re.compile(
    r"(?<![一-鿿々0-9])[一-鿿](?![一-鿿々])"
    r"(?=$|[^ぁ-ん]|[はをにのでもへ]|が(?![らりるれろっ])|と(?![すしさせそ]))"
)
# 1文字では文書を絞り込めない漢字（疑問詞・代名詞・形式名詞・助数詞など）。
_SINGLE_KANJI_STOPWORDS = frozenset(
    "何方時事物者人私誰今中上下前後際為所等他分的次第回個件度日月年"
)
_MAX_KEYWORDS = 8
# 空白で区切って書かれた、隣り合う英単語（「VS Code」）。重なりも拾うため先読みにする。
_WORD_PAIR_PATTERN = re.compile(
    r"(?<![A-Za-z0-9._+\-/])(?=([A-Za-z][A-Za-z0-9]+ [A-Za-z][A-Za-z0-9]+)(?![A-Za-z0-9._+\-/]))"
)

_COMPOUND_PATTERN = re.compile(r"[一-鿿々]{4,}")


def extract_keywords(query: str) -> list[str]:
    """クエリからKeyword検索に使う語を取り出す（重複なし、最大8語）。

    2文字以上の語を出現順に並べ、その後ろに1文字の漢字と、隣り合う英単語の組（「VS Code」）を置く
    （上限を超えたら後ろから捨てる）。
    """
    query = unicodedata.normalize("NFKC", query)
    words = _KEYWORD_PATTERN.findall(query)
    singles = [
        kanji
        for kanji in _SINGLE_KANJI_PATTERN.findall(query)
        if kanji not in _SINGLE_KANJI_STOPWORDS
    ]
    unique: dict[str, str] = {}
    for word in words + singles + _WORD_PAIR_PATTERN.findall(query):
        unique.setdefault(word.lower(), word)
    return list(unique.values())[:_MAX_KEYWORDS]


def compound_bigrams(keyword: str) -> list[str]:
    """4文字以上の漢字の語を、2文字ずつに分ける（それ以外の語は空）。

    「遠心分離機使用方法」で「遠心分離機の使用方法」を見つけるため、辞書を使わずに
    部分的な一致を調べる。
    """
    if not _COMPOUND_PATTERN.fullmatch(keyword):
        return []
    return list(dict.fromkeys(keyword[i : i + 2] for i in range(len(keyword) - 1)))


def _required_bigrams(bigrams: list[str]) -> int:
    return (len(bigrams) + 1) // 2


def spelling_variants(keyword: str) -> list[str]:
    """正規化済みの語と、区切り方や長音だけが違う書き方を返す。

    - 「fine-tuning」: 「fine tuning」「finetuning」など
    - 「vscode」: どこで区切るか分からないため、2文字以上ずつに分けたすべて（「vs code」など）。
      条件が増えて遅くなるため、15文字までの語に限る
    - 「vs code」（隣り合う英単語の組）: つなげた「vscode」だけ（分けた形は、各単語で一致する）
    - 「サーバー」: 「サーバ」（「サーバー」にも一致する）
    """
    if re.fullmatch(r"[ァ-ヺー]{3,}ー", keyword):
        return [keyword[:-1]]
    if " " in keyword:
        return [keyword.replace(" ", "")]
    if re.fullmatch(r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)+", keyword):
        replaced = [re.sub(r"[-_]", separator, keyword) for separator in ("-", "_", " ", "")]
        return list(dict.fromkeys([keyword, *replaced]))
    if re.fullmatch(r"[a-z][a-z0-9]{4,14}", keyword):
        splits = range(2, len(keyword) - 1)
        return [keyword, *(f"{keyword[:i]}{s}{keyword[i:]}" for i in splits for s in " -")]
    return [keyword]


def _includes(normalized_text: str, keyword: str) -> bool:
    """正規化済みの本文に語が含まれるか。英字の語は、別の英単語の途中には一致させない。

    「AI」が train に、「LoRA」が exploration に一致するのを防ぐ。3文字以下の語は後ろにも
    英字が続かないこと（複数形のsは除く）を求め、長い語は「Qwen」と「Qwen3」のような続きを許す。
    """
    variants = spelling_variants(keyword)
    if not re.match(r"[a-z]", keyword):
        return any(v in normalized_text for v in variants)
    ending = r"(?!s?[a-rt-z]|ss)" if len(keyword) <= 3 else ""
    pattern = "|".join(map(re.escape, variants))
    return re.search(rf"(?<![a-z])(?:{pattern}){ending}", normalized_text) is not None


def keyword_score(text: str, keywords: list[str]) -> float:
    """textに含まれるキーワードの種類数。

    長い漢字の語は、そのまま含まれなくても2文字ずつの半分以上が含まれれば、その割合を加える。
    """
    normalized = normalize_text(text)
    score = 0.0
    for keyword in map(normalize_text, keywords):
        if " " in keyword:
            # 「vscode」と書かれた文書を、「vs code」と書かれた文書と同じ点にする。
            if _includes(normalized, keyword):
                score += sum(not _includes(normalized, word) for word in keyword.split())
        elif _includes(normalized, keyword):
            score += 1.0
        elif bigrams := compound_bigrams(keyword):
            matched = sum(1 for b in bigrams if b in normalized)
            if matched >= _required_bigrams(bigrams):
                score += matched / len(bigrams)
    return score


def _contains(text: str) -> qmodels.FieldCondition:
    # 全文インデックスの無いフィールドへのMatchTextは、部分一致になる。
    return qmodels.FieldCondition(key=KEYWORD_FIELD, match=qmodels.MatchText(text=text))


def keyword_condition(keyword: str) -> qmodels.FieldCondition | qmodels.Filter:
    """keyword_scoreが0より大きくなりうるチャンクを選ぶ、Qdrantの条件。

    英単語の途中への一致も含むため、選んだ後にkeyword_scoreで除く。
    """
    keyword = normalize_text(keyword)
    bigrams = compound_bigrams(keyword)
    if not bigrams:
        variants = [_contains(v) for v in spelling_variants(keyword)]
        return variants[0] if len(variants) == 1 else qmodels.Filter(should=variants)
    # 語がそのまま含まれるチャンクは、2文字ずつもすべて含むため、この条件だけで足りる。
    return qmodels.Filter(
        min_should=qmodels.MinShould(
            conditions=[_contains(b) for b in bigrams], min_count=_required_bigrams(bigrams)
        )
    )


def rrf_fuse(rankings: list[list[Chunk]], k: int = 60) -> list[Chunk]:
    """Reciprocal Rank Fusionで複数の順位付けを統合する。

    同一チャンク（document_id, chunk_index）は1つにまとめ、scoreをRRFスコアに置き換える。
    """
    scores: dict[tuple[str, int], float] = {}
    first_seen: dict[tuple[str, int], Chunk] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, start=1):
            scores[chunk.key] = scores.get(chunk.key, 0.0) + 1.0 / (k + rank)
            first_seen.setdefault(chunk.key, chunk)
    fused = [replace(first_seen[key], score=score) for key, score in scores.items()]
    fused.sort(key=lambda c: c.score, reverse=True)
    return fused


def rerank_chunks(query: str, chunks: list[Chunk], reranker: Reranker) -> list[Chunk]:
    """Rerankerの関連度スコアでchunksを並べ替える（scoreは関連度0〜1に置き換わる）。"""
    if not chunks:
        return []
    ranked = reranker.rerank(query, [c.text for c in chunks])
    return [replace(chunks[index], score=score) for index, score in ranked]


class SearchService:
    def __init__(
        self,
        qdrant: QdrantClient,
        collection: str,
        overfetch_factor: int = 5,
        keyword_scan_limit: int = 1000,
    ) -> None:
        self._qdrant = qdrant
        self._collection = collection
        self._overfetch_factor = overfetch_factor
        self._keyword_scan_limit = keyword_scan_limit

    def search(self, query_vector: list[float], limit: int) -> list[SearchResult]:
        """Semantic Search（Phase 3）。文書単位で重複排除して返す。"""
        response = self._qdrant.query_points(
            collection_name=self._collection,
            query=query_vector,
            limit=limit * self._overfetch_factor,
            with_payload=True,
        )
        return dedupe_by_document(response.points, limit)

    def dense_chunks(self, query_vector: list[float], limit: int) -> list[Chunk]:
        response = self._qdrant.query_points(
            collection_name=self._collection,
            query=query_vector,
            limit=limit,
            with_payload=True,
        )
        return [c for p in response.points if (c := point_to_chunk(p, p.score)) is not None]

    def keyword_chunks(self, keywords: list[str], limit: int) -> list[Chunk]:
        """いずれかのキーワードをタイトルか本文に含むチャンクを、含むキーワードの種類数の多い順に返す。"""
        if not keywords:
            return []
        points, _ = self._qdrant.scroll(
            collection_name=self._collection,
            scroll_filter=qmodels.Filter(
                should=[keyword_condition(kw) for kw in keywords]
            ),
            limit=self._keyword_scan_limit,
            with_payload=True,
            with_vectors=False,
        )
        chunks = [c for p in points if (c := point_to_chunk(p, 0.0)) is not None]
        scored = [replace(c, score=keyword_score(c.titled_text, keywords)) for c in chunks]
        scored = [c for c in scored if c.score > 0]
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit]

    def candidate_chunks(
        self, query: str, query_vector: list[float], candidates: int
    ) -> list[Chunk]:
        """Dense + KeywordをRRFで統合し、上位candidates件を返す（Rerank前の候補）。"""
        dense = self.dense_chunks(query_vector, candidates)
        keyword = self.keyword_chunks(extract_keywords(query), candidates)
        return rrf_fuse([dense, keyword])[:candidates]

    def hybrid_chunks(
        self,
        query: str,
        query_vector: list[float],
        candidates: int,
        reranker: Reranker | None,
    ) -> list[Chunk]:
        """Dense + KeywordをRRFで統合し、上位candidates件をRerankerで並べ替えて返す。

        Rerankerがない・失敗した場合はRRF順のまま返す（検索自体は止めない）。
        """
        fused = self.candidate_chunks(query, query_vector, candidates)
        if reranker is None:
            return fused
        try:
            return rerank_chunks(query, fused, reranker)
        except Exception:
            logger.exception("Rerankに失敗したため、RRF順の結果を返します")
            return fused
