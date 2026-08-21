"""OpenAI 兼容协议实现:DeepSeek / Qwen / Moonshot / OpenAI / Kimi 等通用。

快慢路由通过 reasoning_effort(思考档)实现:fast=True 用快速档(默认 low),
fast=False 用高级档(默认 high);端点不支持该参数(非思考型模型)时自动降级为不传。
"""
from typing import AsyncIterator

from openai import AsyncOpenAI

from .base import LLMError, LLMProvider


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        reasoning_effort: str = "high",
        reasoning_effort_fast: str = "low",
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ):
        if not api_key:
            raise LLMError("LLM_API_KEY 未配置,请在 .env 中填写(参考 .env.example)")
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.reasoning_effort_fast = reasoning_effort_fast
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    def _effort(self, fast: bool) -> str:
        return self.reasoning_effort_fast if fast else self.reasoning_effort

    @staticmethod
    def _effort_rejected(e: Exception) -> bool:
        """端点不认识 reasoning_effort 参数(非思考型模型)时,降级为不传重试。"""
        return "reasoning_effort" in str(e)

    def _empty_content_error(self, finish_reason=None) -> LLMError:
        return LLMError(
            f"模型返回空内容(finish_reason={finish_reason})。"
            f"思考型模型的推理过程同样占用 max_tokens(当前 {self.max_tokens}),"
            f"请调大 LLM_MAX_TOKENS(建议 16384)"
        )

    def _messages(self, system: str, user: str) -> list:
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def _kwargs(self, effort: str | None) -> dict:
        kwargs = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if effort:
            kwargs["extra_body"] = {"reasoning_effort": effort}
        return kwargs

    async def chat(self, system: str, user: str, fast: bool = False) -> str:
        try:
            return await self._chat_once(system, user, self._effort(fast))
        except LLMError as e:
            if not self._effort_rejected(e):
                raise
            return await self._chat_once(system, user, None)

    async def _chat_once(self, system: str, user: str, effort: str | None) -> str:
        try:
            resp = await self.client.chat.completions.create(
                messages=self._messages(system, user), **self._kwargs(effort)
            )
            content = resp.choices[0].message.content or ""
            if not content.strip():
                raise self._empty_content_error(resp.choices[0].finish_reason)
            return content
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"LLM 调用失败: {e}") from e

    async def chat_stream(
        self, system: str, user: str, fast: bool = False
    ) -> AsyncIterator[str]:
        yielded = False
        try:
            async for delta in self._stream_once(system, user, self._effort(fast)):
                yielded = True
                yield delta
        except LLMError as e:
            # 已开始输出则无法安全重试(会重复内容),直接抛出
            if yielded or not self._effort_rejected(e):
                raise
            async for delta in self._stream_once(system, user, None):
                yield delta

    async def _stream_once(
        self, system: str, user: str, effort: str | None
    ) -> AsyncIterator[str]:
        try:
            stream = await self.client.chat.completions.create(
                messages=self._messages(system, user),
                stream=True,
                **self._kwargs(effort),
            )
            total = ""
            finish_reason = None
            async for chunk in stream:
                finish_reason = chunk.choices[0].finish_reason or finish_reason
                delta = chunk.choices[0].delta.content
                if delta:
                    total += delta
                    yield delta
            if not total.strip():
                raise self._empty_content_error(finish_reason)
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"LLM 调用失败: {e}") from e
