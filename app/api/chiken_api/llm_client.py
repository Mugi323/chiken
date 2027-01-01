"""LLM（llama.cpp, OpenAI互換API, Issue #48）クライアント。"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger("chiken-api")

# Qwen3は思考モードを無効にしても、空の <think></think> を出力することがあるため取り除く。
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)

# チャットテンプレートで増える分などの誤差に備えて空けておくトークン数。
CONTEXT_MARGIN_TOKENS = 64
# /tokenize は通常すぐに返る。LLMの障害時に待ち時間を増やさないよう、短く打ち切る。
TOKENIZE_TIMEOUT_SECONDS = 2.0
# /tokenize が失敗したら、この秒数は呼び出さずに文字数で見積もる。
TOKENIZE_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class LLMReply:
    text: str
    # max_tokens（またはコンテキスト長）の上限に達し、応答が途中で切れたか。
    truncated: bool = False


def _render_prompt(messages: list[dict[str, str]]) -> str:
    """トークン数を数えるために、Qwen3のチャットテンプレートに近い形の文字列にする。"""
    turns = [f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages]
    return "".join(turns) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        max_tokens: int = 1024,
        temperature: float = 0.2,
        timeout: float = 120.0,
        context_size: int = 8192,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._prompt_limit = context_size - max_tokens - CONTEXT_MARGIN_TOKENS
        self._tokenize_retry_at = 0.0

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LLMClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fits(self, messages: list[dict[str, str]]) -> bool:
        """messagesと回答用のmax_tokensの合計が、LLMの入力上限に収まるかを返す（Issue #124）。

        Qwen3のトークンは必ず1バイト以上なので、バイト数が上限以下なら数えなくても収まる。
        それを超えるときだけ、LLMの /tokenize で正確に数える。
        """
        prompt = _render_prompt(messages)
        if len(prompt.encode("utf-8")) <= self._prompt_limit:
            return True
        return self._count_tokens(prompt) <= self._prompt_limit

    def _count_tokens(self, prompt: str) -> int:
        """/tokenize で数える。使えないときは、1文字を1トークンとして見積もる。"""
        if time.monotonic() >= self._tokenize_retry_at:
            try:
                resp = self._client.post(
                    "/tokenize", json={"content": prompt}, timeout=TOKENIZE_TIMEOUT_SECONDS
                )
                resp.raise_for_status()
                return len(resp.json()["tokens"])
            except Exception as exc:
                self._tokenize_retry_at = time.monotonic() + TOKENIZE_RETRY_SECONDS
                logger.warning(
                    "トークン数を取得できないため、文字数で見積もります: %s", type(exc).__name__
                )
        return len(prompt)

    def chat(self, messages: list[dict[str, str]]) -> LLMReply:
        """messagesを送り、応答本文と、途中で切れたかどうかを返す。

        Qwen3は既定で思考モードを使い、max_tokensを思考で使い切ると content が空になる
        （docs/design/llm-setup.md）。RAGでは思考は不要なため無効にする。
        """
        resp = self._client.post(
            "/v1/chat/completions",
            json={
                "messages": messages,
                "max_tokens": self._max_tokens,
                "temperature": self._temperature,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        )
        resp.raise_for_status()
        choice = resp.json()["choices"][0]
        content = _THINK_BLOCK.sub("", choice["message"].get("content") or "").strip()
        if not content:
            raise RuntimeError(
                f"LLM returned empty content (finish_reason={choice.get('finish_reason')})"
            )
        return LLMReply(content, truncated=choice.get("finish_reason") == "length")
