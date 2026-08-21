"""LLM 抽象基类:新增大模型只需实现 chat()/chat_stream() 并在 factory 中注册。"""
from abc import ABC, abstractmethod
from typing import AsyncIterator


class LLMError(Exception):
    """LLM 配置缺失或调用失败。"""


class LLMProvider(ABC):
    @abstractmethod
    async def chat(self, system: str, user: str, fast: bool = False) -> str:
        """发送 system + user 消息,返回模型文本输出。fast=True 使用快速模型。"""

    @abstractmethod
    def chat_stream(
        self, system: str, user: str, fast: bool = False
    ) -> AsyncIterator[str]:
        """chat 的流式版本:逐段产出模型文本。fast=True 使用快速模型。"""
