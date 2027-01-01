import pytest

from chiken_api.llm_client import LLMReply
from chiken_api.rag import (
    ABSTAIN_ANSWER,
    HISTORY_MAX_CHARS,
    NO_ANSWER_TEXT,
    REWRITE_SYSTEM_PROMPT,
    SEARCH_QUERY_MAX_CHARS,
    SOURCE_MAX_CHARS,
    SYSTEM_PROMPT,
    AIServiceError,
    EmbeddingError,
    InputTooLongError,
    RagService,
    Turn,
    build_messages,
    build_rewrite_messages,
    drop_oldest_exchange,
    extract_citations,
    is_no_answer,
    parse_search_query,
    select_sources,
    trim_history,
)
from chiken_api.search import Chunk


def _chunk(document_id: str, score: float, text: str = "", chunk_index: int = 0) -> Chunk:
    return Chunk(
        document_id=document_id,
        title=f"タイトル{document_id}",
        url=f"https://knowledge.lab.local/doc/{document_id}",
        chunk_index=chunk_index,
        text=text or f"本文{document_id}",
        score=score,
    )


# --- 純関数 ---


def test_select_sources_applies_threshold_and_top_k():
    chunks = [_chunk("a", 0.9), _chunk("b", 0.8), _chunk("c", 0.5), _chunk("d", 0.1)]
    assert [c.document_id for c in select_sources(chunks, top_k=2, min_score=0.3)] == ["a", "b"]
    assert [c.document_id for c in select_sources(chunks, top_k=5, min_score=0.3)] == [
        "a",
        "b",
        "c",
    ]
    assert select_sources(chunks, top_k=5, min_score=0.95) == []


def test_build_messages_labels_sources_in_order():
    messages = build_messages("PCRの温度は？", [_chunk("a", 0.9, "58度"), _chunk("b", 0.8, "60度")])
    assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    user = messages[1]["content"]
    assert messages[1]["role"] == "user"
    assert "[S1] タイトル: タイトルa\n58度" in user
    assert "[S2] タイトル: タイトルb\n60度" in user
    assert user.index("[S1]") < user.index("[S2]") < user.index("PCRの温度は？")


def test_build_messages_truncates_long_source():
    messages = build_messages("q", [_chunk("a", 0.9, "あ" * (SOURCE_MAX_CHARS + 100))])
    assert "あ" * SOURCE_MAX_CHARS in messages[1]["content"]
    assert "あ" * (SOURCE_MAX_CHARS + 1) not in messages[1]["content"]


def test_build_messages_puts_history_between_system_and_question():
    history = [Turn("user", "PCRの温度は？"), Turn("assistant", "58度です。")]
    messages = build_messages("時間は？", [_chunk("a", 0.9, "30秒")], history)
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "PCRの温度は？"
    assert messages[2]["content"] == "58度です。"
    assert "30秒" in messages[3]["content"] and "時間は？" in messages[3]["content"]


def test_trim_history_keeps_recent_strips_citations_and_truncates():
    history = [
        Turn("user", "古い質問"),
        Turn("assistant", "古い回答[S1]"),
        Turn("user", "  PCRの温度は？ "),
        Turn("assistant", "58度です[S1][S2]。"),
        Turn("user", "あ" * (HISTORY_MAX_CHARS + 10)),
        Turn("assistant", "[S1]"),
    ]
    trimmed = trim_history(history, max_messages=4)
    assert trimmed == [
        Turn("user", "PCRの温度は？"),
        Turn("assistant", "58度です。"),
        Turn("user", "あ" * HISTORY_MAX_CHARS),
    ]
    assert trim_history(history, max_messages=0) == []


def test_trim_history_strips_grouped_citations():
    history = [Turn("assistant", "58度です[S1, S2]。確認します[S1、S3]。")]
    assert trim_history(history, max_messages=2) == [Turn("assistant", "58度です。確認します。")]


def test_build_rewrite_messages_includes_conversation_and_question():
    messages = build_rewrite_messages(
        "その手順は？", [Turn("user", "PCRとは？"), Turn("assistant", "DNAを増やす方法です。")]
    )
    assert messages[0] == {"role": "system", "content": REWRITE_SYSTEM_PROMPT}
    user = messages[1]["content"]
    assert "ユーザー: PCRとは？" in user
    assert "アシスタント: DNAを増やす方法です。" in user
    assert user.index("DNAを増やす") < user.index("その手順は？")


def test_parse_search_query():
    assert parse_search_query("PCRの手順", "q") == "PCRの手順"
    assert parse_search_query("\n検索クエリ：「PCRの手順」\n説明", "q") == "PCRの手順"
    assert parse_search_query("  \n ", "元の質問") == "元の質問"
    assert len(parse_search_query("あ" * 500, "q")) == SEARCH_QUERY_MAX_CHARS


def test_system_prompt_states_design_principles():
    assert "断定しない" in SYSTEM_PROMPT
    assert NO_ANSWER_TEXT in SYSTEM_PROMPT
    assert "[S1]" in SYSTEM_PROMPT
    assert "```" in SYSTEM_PROMPT


def test_extract_citations_ordered_unique_and_in_range():
    answer = "58度です[S2]。プライマーも確認します[S1][S2]。[S9]は存在しない。[S0]"
    assert extract_citations(answer, source_count=3) == [2, 1]


@pytest.mark.parametrize(
    "answer",
    ["58度です[S1, S2]。", "58度です[S1、S2]。", "58度です[S1，S2]。", "58度です[S1 S2]。"],
)
def test_extract_citations_reads_grouped_ids(answer):
    assert extract_citations(answer, source_count=3) == [1, 2]


def test_extract_citations_ignores_out_of_range_id_in_group():
    assert extract_citations("答え[S2, S9]。", source_count=3) == [2]


def test_extract_citations_none():
    assert extract_citations("出典なしの回答", source_count=3) == []


def test_is_no_answer():
    assert is_no_answer("資料からは分かりません。")
    assert is_no_answer("  資料からは分かりません")
    assert not is_no_answer("58度です[S1]。")


# --- RagService ---


class _Embedder:
    def __init__(self, vectors=None, error=None):
        self.vectors = [[0.1]] if vectors is None else vectors
        self.error = error

    def embed(self, texts):
        if self.error:
            raise self.error
        return self.vectors


class _Search:
    def __init__(self, chunks):
        self.chunks = chunks
        self.calls = []

    def candidate_chunks(self, query, vector, candidates):
        self.calls.append((query, vector, candidates))
        return self.chunks


class _Reranker:
    def __init__(self, ranked=None, error=None):
        self.ranked = ranked or []
        self.error = error

    def rerank(self, query, texts):
        if self.error:
            raise self.error
        return self.ranked


def _length(messages):
    return sum(len(m["content"]) for m in messages)


class _LLM:
    def __init__(
        self,
        answer="",
        error=None,
        rewrite="書き換えたクエリ",
        rewrite_error=None,
        truncated=False,
        max_chars=None,
    ):
        self.max_chars = max_chars
        self.answer = answer
        self.truncated = truncated
        self.error = error
        self.rewrite = rewrite
        self.rewrite_error = rewrite_error
        self.messages = None
        self.rewrite_messages = None

    def fits(self, messages):
        return self.max_chars is None or _length(messages) <= self.max_chars

    def chat(self, messages):
        if messages[0]["content"] == REWRITE_SYSTEM_PROMPT:
            self.rewrite_messages = messages
            if self.rewrite_error:
                raise self.rewrite_error
            return LLMReply(self.rewrite)
        self.messages = messages
        if self.error:
            raise self.error
        return LLMReply(self.answer, truncated=self.truncated)


def _service(chunks, ranked, llm, embedder=None, reranker=None, **kwargs):
    return RagService(
        _Search(chunks),
        embedder or _Embedder(),
        reranker or _Reranker(ranked),
        llm,
        **kwargs,
    )


def test_answer_with_citations():
    chunks = [_chunk("a", 0.03, "無関係"), _chunk("b", 0.02, "アニーリング温度は58度")]
    llm = _LLM("アニーリング温度は58度です[S1]。")
    result = _service(chunks, [(1, 0.95), (0, 0.01)], llm, min_score=0.3).answer("温度は？")

    assert result.answer == "アニーリング温度は58度です[S1]。"
    assert not result.abstained
    assert [(s.id, s.chunk.document_id, s.chunk.score, s.cited) for s in result.sources] == [
        ("S1", "b", 0.95, True)
    ]
    assert "アニーリング温度は58度" in llm.messages[1]["content"]
    assert set(result.timings_ms) == {"search_ms", "rerank_ms", "llm_ms"}


def test_answer_marks_uncited_sources():
    chunks = [_chunk("a", 0), _chunk("b", 0)]
    llm = _LLM("答え[S2]。")
    result = _service(chunks, [(0, 0.9), (1, 0.8)], llm).answer("q")
    assert [(s.id, s.cited) for s in result.sources] == [("S1", False), ("S2", True)]


def test_answer_marks_sources_cited_in_group():
    chunks = [_chunk("a", 0), _chunk("b", 0), _chunk("c", 0)]
    llm = _LLM("答え[S1, S3]。")
    result = _service(chunks, [(0, 0.9), (1, 0.8), (2, 0.7)], llm).answer("q")
    assert [(s.id, s.cited) for s in result.sources] == [
        ("S1", True),
        ("S2", False),
        ("S3", True),
    ]


@pytest.mark.parametrize("truncated", [True, False])
def test_answer_reports_whether_llm_output_was_truncated(truncated):
    llm = _LLM("答え[S1]。続きは", truncated=truncated)
    result = _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("q")
    assert result.truncated is truncated


def test_answer_abstains_without_calling_llm_when_no_source_passes_threshold():
    llm = _LLM("呼ばれないはず")
    result = _service([_chunk("a", 0)], [(0, 0.05)], llm, min_score=0.3).answer("q")
    assert result.abstained
    assert result.answer == ABSTAIN_ANSWER
    assert result.sources == []
    assert llm.messages is None
    assert result.timings_ms["llm_ms"] == 0


def test_answer_abstains_when_no_candidates():
    llm = _LLM("呼ばれないはず")
    result = _service([], [], llm).answer("q")
    assert result.abstained
    assert llm.messages is None


def test_answer_flags_llm_no_answer_as_abstained():
    llm = _LLM(NO_ANSWER_TEXT)
    result = _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("q")
    assert result.abstained
    assert result.answer == NO_ANSWER_TEXT
    assert [s.cited for s in result.sources] == [False]


def test_answer_respects_top_k_override():
    chunks = [_chunk(str(i), 0) for i in range(5)]
    ranked = [(i, 0.9 - i * 0.01) for i in range(5)]
    llm = _LLM("答え[S1]")
    result = _service(chunks, ranked, llm, top_k=5).answer("q", top_k=2)
    assert len(result.sources) == 2


def test_answer_passes_candidates_setting_to_search():
    search = _Search([])
    RagService(search, _Embedder(), _Reranker(), _LLM(), candidates=7).answer("質問")
    assert search.calls == [("質問", [0.1], 7)]


def test_answer_raises_embedding_error():
    with pytest.raises(EmbeddingError):
        _service([], [], _LLM(), embedder=_Embedder(error=RuntimeError("down"))).answer("q")
    with pytest.raises(EmbeddingError):
        _service([], [], _LLM(), embedder=_Embedder(vectors=[])).answer("q")


def test_answer_raises_ai_service_error_on_reranker_failure():
    reranker = _Reranker(error=RuntimeError("down"))
    with pytest.raises(AIServiceError):
        _service([_chunk("a", 0)], [], _LLM(), reranker=reranker).answer("q")


def test_answer_raises_ai_service_error_on_llm_failure():
    llm = _LLM(error=RuntimeError("down"))
    with pytest.raises(AIServiceError):
        _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("q")


# --- 会話履歴（Issue #87） ---


class _RecordingEmbedder(_Embedder):
    def __init__(self):
        super().__init__()
        self.texts = None

    def embed(self, texts):
        self.texts = texts
        return super().embed(texts)


def test_answer_with_history_searches_with_rewritten_query():
    search = _Search([_chunk("a", 0, "手順本文")])
    embedder = _RecordingEmbedder()
    llm = _LLM("手順です[S1]。", rewrite="PCRの手順")
    history = [Turn("user", "PCRとは？"), Turn("assistant", "DNAを増やす方法です[S1]。")]
    result = RagService(search, embedder, _Reranker([(0, 0.9)]), llm).answer(
        "その手順は？", history=history
    )

    assert embedder.texts == ["PCRの手順"]
    assert search.calls[0][0] == "PCRの手順"
    assert "その手順は？" in llm.rewrite_messages[1]["content"]
    # 回答には書き換え前の質問と、[Sn]を除いた履歴を渡す
    assert llm.messages[1] == {"role": "user", "content": "PCRとは？"}
    assert llm.messages[2] == {"role": "assistant", "content": "DNAを増やす方法です。"}
    assert llm.messages[3]["content"].endswith("その手順は？")
    assert result.answer == "手順です[S1]。"
    assert "rewrite_ms" in result.timings_ms


def test_answer_without_history_does_not_rewrite():
    embedder = _RecordingEmbedder()
    llm = _LLM("答え[S1]")
    RagService(_Search([_chunk("a", 0)]), embedder, _Reranker([(0, 0.9)]), llm).answer("質問")
    assert llm.rewrite_messages is None
    assert embedder.texts == ["質問"]


def test_answer_ignores_history_when_disabled():
    llm = _LLM("答え[S1]")
    _service([_chunk("a", 0)], [(0, 0.9)], llm, history_messages=0).answer(
        "質問", history=[Turn("user", "前の質問")]
    )
    assert llm.rewrite_messages is None
    assert len(llm.messages) == 2


def test_answer_raises_ai_service_error_on_rewrite_failure():
    llm = _LLM(rewrite_error=RuntimeError("down"))
    with pytest.raises(AIServiceError):
        _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("q", history=[Turn("user", "前")])


# --- LLMの入力上限（Issue #124） ---


def _long_history():
    return [
        Turn(role, f"{role}{i}" + "あ" * 500) for i in range(1, 4) for role in ("user", "assistant")
    ]


def test_drop_oldest_exchange_removes_question_and_its_answer():
    history = [Turn("user", "1"), Turn("assistant", "2"), Turn("user", "3")]
    assert drop_oldest_exchange(history) == [Turn("user", "3")]
    assert drop_oldest_exchange([Turn("assistant", "1"), Turn("user", "2")]) == [Turn("user", "2")]
    assert drop_oldest_exchange([Turn("user", "1")]) == []


def test_short_conversation_messages_are_unchanged():
    llm = _LLM("58度です[S1]。", max_chars=5000)
    history = [Turn("user", "PCRとは？"), Turn("assistant", "DNAを増やす方法です[S1]。")]
    _service([_chunk("a", 0, "58度")], [(0, 0.9)], llm).answer("温度は？", history=history)
    # 上限の処理を入れる前の内容を、そのまま書き出したもの
    assert llm.messages == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "PCRとは？"},
        {"role": "assistant", "content": "DNAを増やす方法です。"},
        {
            "role": "user",
            "content": "# 資料\n\n[S1] タイトル: タイトルa\n58度\n\n# 質問\n\n温度は？",
        },
    ]
    assert llm.rewrite_messages == [
        {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "# これまでの会話\n\nユーザー: PCRとは？\n\n"
            "アシスタント: DNAを増やす方法です。\n\n# 最新の質問\n\n温度は？\n\n# 検索クエリ",
        },
    ]


def test_long_conversation_drops_oldest_exchanges_first():
    chunk = _chunk("a", 0, "根拠本文")
    history = _long_history()
    limit = _length(build_messages("温度は？", [chunk], history[2:]))
    llm = _LLM("答え[S1]", max_chars=limit)
    result = _service([chunk], [(0, 0.9)], llm).answer("温度は？", history=history)
    assert llm.messages == build_messages("温度は？", [chunk], history[2:])
    assert [s.id for s in result.sources] == ["S1"]


def test_long_sources_drop_all_history_then_lowest_ranked_source():
    chunks = [_chunk(d, 0, d * 1000) for d in "abc"]
    limit = _length(build_messages("温度は？", chunks[:2]))
    llm = _LLM("答え[S1]", max_chars=limit)
    result = _service(chunks, [(0, 0.9), (1, 0.8), (2, 0.7)], llm).answer(
        "温度は？", history=[Turn("user", "前の質問"), Turn("assistant", "前の回答")]
    )
    assert llm.messages == build_messages("温度は？", chunks[:2])
    # 実際に渡した根拠だけを返す
    assert [s.chunk.document_id for s in result.sources] == ["a", "b"]


def test_raises_without_calling_llm_when_question_and_one_source_do_not_fit():
    llm = _LLM("呼ばれないはず", max_chars=10)
    with pytest.raises(InputTooLongError):
        _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("質問")
    assert llm.messages is None


def test_rewrite_drops_oldest_exchanges_when_too_long():
    history = _long_history()
    limit = _length(build_rewrite_messages("温度は？", history[4:]))
    llm = _LLM("答え[S1]", max_chars=limit)
    _service([_chunk("a", 0)], [(0, 0.9)], llm).answer("温度は？", history=history)
    assert llm.rewrite_messages == build_rewrite_messages("温度は？", history[4:])


def test_rewrite_is_skipped_when_no_history_fits():
    embedder = _RecordingEmbedder()
    history = [Turn("user", "あ" * 1000)]
    limit = _length(build_rewrite_messages("温度は？", history)) - 1
    llm = _LLM("答え[S1]", max_chars=limit)
    _service([_chunk("a", 0)], [(0, 0.9)], llm, embedder=embedder).answer(
        "温度は？", history=history
    )
    assert llm.rewrite_messages is None
    assert embedder.texts == ["温度は？"]
