import json

import httpx
import pytest

from chiken_api.llm_client import CONTEXT_MARGIN_TOKENS, LLMClient, LLMReply
from chiken_api.rag import RagService, Turn
from chiken_api.search import Chunk


def _client(handler, api_key="secret", max_tokens=256, context_size=8192) -> LLMClient:
    client = LLMClient("http://llm:80", api_key, max_tokens=max_tokens, context_size=context_size)
    client._client = httpx.Client(
        base_url="http://llm:80",
        headers=client._client.headers,
        transport=httpx.MockTransport(handler),
    )
    return client


def _response(content, finish_reason="stop"):
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]},
    )


def test_chat_sends_messages_with_thinking_disabled_and_auth():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.read())
        return _response("答え[S1]")

    messages = [{"role": "user", "content": "質問"}]
    assert _client(handler).chat(messages) == LLMReply("答え[S1]", truncated=False)
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer secret"
    assert seen["body"]["messages"] == messages
    assert seen["body"]["max_tokens"] == 256
    assert seen["body"]["chat_template_kwargs"] == {"enable_thinking": False}


def test_chat_omits_auth_header_without_api_key():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return _response("ok")

    _client(handler, api_key="").chat([])
    assert seen["auth"] is None


def test_chat_strips_empty_think_block():
    assert _client(lambda r: _response("<think>\n\n</think>\n\n答え")).chat([]).text == "答え"


def test_chat_reports_truncated_when_max_tokens_reached():
    reply = _client(lambda r: _response("途中まで", finish_reason="length")).chat([])
    assert reply == LLMReply("途中まで", truncated=True)


def test_chat_raises_on_empty_content():
    with pytest.raises(RuntimeError, match="length"):
        _client(lambda r: _response("", finish_reason="length")).chat([])
    with pytest.raises(RuntimeError):
        _client(lambda r: _response(None)).chat([])


def test_chat_raises_on_http_error():
    with pytest.raises(httpx.HTTPStatusError):
        _client(lambda r: httpx.Response(401)).chat([])


# --- 入力上限（Issue #124） ---


def test_fits_skips_tokenize_when_bytes_are_within_limit():
    def handler(request):
        raise AssertionError("呼ばれないはず")

    assert _client(handler).fits([{"role": "user", "content": "短い質問"}])


def test_fits_reserves_max_tokens_and_margin():
    limit = 8192 - 256 - CONTEXT_MARGIN_TOKENS
    messages = [{"role": "user", "content": "あ" * 5000}]
    seen = {}

    def handler(count):
        def _handle(request):
            seen["path"] = request.url.path
            seen["auth"] = request.headers.get("authorization")
            seen["content"] = json.loads(request.read())["content"]
            return httpx.Response(200, json={"tokens": [0] * count})

        return _handle

    assert _client(handler(limit)).fits(messages)
    assert not _client(handler(limit + 1)).fits(messages)
    assert seen["path"] == "/tokenize"
    assert seen["auth"] == "Bearer secret"
    assert "あ" * 5000 in seen["content"]


@pytest.mark.parametrize("failure", ["http", "timeout", "body"])
def test_fits_estimates_by_characters_when_tokenize_fails(failure):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(503 if failure == "http" else 200, json={})

    client = _client(handler)
    assert client.fits([{"role": "user", "content": "あ" * 5000}])
    assert not client.fits([{"role": "user", "content": "あ" * 8000}])
    # 失敗した直後は呼び直さず、待ち時間を増やさない
    assert calls == ["/tokenize"]


def test_fits_calls_tokenize_again_after_retry_interval(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("chiken_api.llm_client.time.monotonic", lambda: now[0])
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(503)

    client = _client(handler)
    messages = [{"role": "user", "content": "あ" * 5000}]
    client.fits(messages)
    now[0] += 31
    client.fits(messages)
    assert len(calls) == 2


def test_rag_requests_stay_within_context_size():
    """長い会話と長い根拠でも、LLMに送る全体とmax_tokensの合計が上限を超えない。"""
    sent = []

    def handler(request):
        body = json.loads(request.read())
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [0] * len(body["content"])})
        sent.append(body)
        return _response("答え[S1]")

    class _Embedder:
        def embed(self, texts):
            return [[0.1]]

    class _Search:
        def candidate_chunks(self, query, vector, candidates):
            return [Chunk(str(i), "題", "https://example.com", i, "資" * 1500, 0) for i in range(5)]

    class _Reranker:
        def rerank(self, query, texts):
            return [(i, 0.9 - i * 0.1) for i in range(len(texts))]

    history = [Turn(r, "話" * 1000) for _ in range(3) for r in ("user", "assistant")]
    question = "問" * 1500
    rag = RagService(_Search(), _Embedder(), _Reranker(), _client(handler, max_tokens=1024))
    result = rag.answer(question, history=history)

    assert len(sent) == 2  # 書き換えと回答
    for body in sent:
        assert sum(len(m["content"]) for m in body["messages"]) + body["max_tokens"] <= 8192
        assert question in body["messages"][-1]["content"]
    assert 1 <= len(result.sources) < 5
