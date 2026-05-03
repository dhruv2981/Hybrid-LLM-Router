from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model_simple: str = "meta-llama/llama-3.3-70b-instruct"
    openrouter_model_medium: str = "google/gemini-2.0-flash-001"
    openrouter_model_complex: str = "google/gemini-2.5-pro-preview-05-06"
    # Small/cheap model for complexity labels only (same OpenRouter API key as chat).
    openrouter_classifier_model: str = "openai/gpt-4o-mini"
    openrouter_classifier_timeout: float = 60.0

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_local_chat_model: str = "qwen3.5:8b"

    router_host: str = "0.0.0.0"
    router_port: int = 8000
    router_database_path: str = "./router.db"

    router_daily_budget_usd: float = 0.0
    router_monthly_budget_usd: float = 0.0

    price_simple_input_per_1m: float = 0.1
    price_simple_output_per_1m: float = 0.1
    price_medium_input_per_1m: float = 0.1
    price_medium_output_per_1m: float = 0.3
    price_complex_input_per_1m: float = 1.25
    price_complex_output_per_1m: float = 10.0
    price_local_input_per_1m: float = 0.0
    price_local_output_per_1m: float = 0.0

    ollama_chat_timeout: float = 600.0
    openrouter_timeout: float = 600.0

    def price_for_tier(self, tier: str, *, input_tokens: bool) -> float:
        t = tier.lower()
        suffix = "input" if input_tokens else "output"
        attr = f"price_{t}_{suffix}_per_1m"
        return float(getattr(self, attr, 0.0))


@lru_cache
def get_settings() -> Settings:
    return Settings()
