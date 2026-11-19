"""OpenAI-совместимый клиент для обработки документов моделью."""

from app.infrastructure.llm.client import LLMClient, LLMConfigData, LLMError

__all__ = ["LLMClient", "LLMConfigData", "LLMError"]
