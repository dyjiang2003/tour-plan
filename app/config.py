"""全局配置:从 .env 读取,各项说明见 .env.example(模板即文档)。"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # ----- LLM -----
    llm_provider: str = "openai_compatible"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    # 快慢路由用思考档区分:fast=快速档(对话轮),否则高级档(复杂轮/攻略生成)
    # 可选 low / high / max;端点不支持该参数时自动降级为不传
    llm_reasoning_effort: str = "high"
    llm_reasoning_effort_fast: str = "low"
    llm_temperature: float = 0.7
    llm_max_tokens: int = 4096

    # ----- 搜索 -----
    search_provider: str = "duckduckgo"  # duckduckgo | tavily
    tavily_api_key: str = ""
    search_results_per_query: int = 5
    search_max_pages: int = 12
    page_fetch_timeout: int = 15
    max_content_chars: int = 3000

    # ----- 平台爬取 -----
    enabled_platforms: str = "p12306,zhihu"
    secrets_dir: str = ".secrets"
    cookie_encryption_key: str = ""  # 可选 Fernet 密钥;空 = 明文+0600
    platform_min_interval_seconds: float = 5.0
    platform_max_interval_seconds: float = 15.0
    platform_max_requests_per_day: int = 200

    # ----- 高德地图(免费 Web 服务 key,申请见 .env.example)-----
    amap_api_key: str = ""

    # ----- API 服务 -----
    api_host: str = "0.0.0.0"
    api_port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
