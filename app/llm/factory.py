"""按配置创建 LLM provider。新增 provider 时在 _ALIASES / 分支中注册即可。"""
from app.config import Settings

from .base import LLMError, LLMProvider
from .openai_compatible import OpenAICompatibleProvider

# 这些名字都走 OpenAI 兼容协议,仅 base_url/model 不同
_ALIASES = {"openai_compatible", "openai", "deepseek", "qwen", "moonshot", "kimi"}


def create_llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider in _ALIASES:
        return OpenAICompatibleProvider(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            reasoning_effort=settings.llm_reasoning_effort,
            reasoning_effort_fast=settings.llm_reasoning_effort_fast,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
        )
    raise LLMError(
        f"未知的 LLM_PROVIDER: {settings.llm_provider}(可选: {sorted(_ALIASES)})"
    )
