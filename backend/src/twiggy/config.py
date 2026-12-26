"""Application settings, loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Infrastructure ---
    database_url: str = "postgresql://twiggy:twiggy@localhost:5432/twiggy"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_retry_attempts: int = 4
    # Client-side guards: a hung/black-holed connection must fail fast and be retried, not block for minutes.
    db_command_timeout_seconds: float = 20.0
    db_connect_timeout_seconds: float = 15.0
    cors_origins: str = "http://localhost:5173"
    log_level: str = "INFO"

    # --- Auth ---
    jwt_secret: str = Field(default="dev-insecure-secret-change-me-please-32b", min_length=32)
    jwt_ttl_minutes: int = 60 * 24 * 7
    eval_token_enabled: bool = True
    eval_token_ttl_minutes: int = 60 * 24
    eval_token_rate_per_minute: int = 120

    # --- Commerce rules ---
    confirmation_ttl_seconds: int = 300
    high_value_threshold: int = 2000
    delivery_fee: int = 0
    delivery_radius_km: float = 15.0
    travel_minutes_per_km: float = 2.5
    min_travel_minutes: int = 3
    max_qty_per_line: int = 20
    max_cart_items: int = 40

    # --- Suggestions ---
    # Decides whether an order fell on a weekday or a weekend in the user's local time.
    # 330 = IST. India has no daylight saving, so a fixed offset needs no timezone database.
    local_utc_offset_minutes: int = Field(default=330, ge=-720, le=840)
    # A restaurant or dish becomes a favourite once it is in MORE than this many orders.
    favourite_after_orders: int = Field(default=2, ge=1)

    # --- Weather (Open-Meteo, no API key) ---
    weather_api_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_timeout_seconds: float = 2.5
    weather_cache_seconds: float = 30 * 60
    weather_retry_seconds: float = 60  # how long a failed lookup is not retried

    # --- Order simulator ---
    # Real seconds = simulated seconds / sim_speedup. 30 => a 30 min order lasts ~1 min.
    sim_speedup: float = 30.0
    sim_accept_seconds: float = 30.0
    sim_prepare_seconds: float = 45.0
    sim_tick_seconds: float = 1.0
    sim_enabled: bool = True

    # --- LLM (OpenAI-compatible chat completions endpoint) ---
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 5
    llm_max_tool_steps: int = 10
    llm_turn_deadline_seconds: float = 150.0
    llm_temperature: float = 0.2
    # Gemini: 'low'/'medium'/'high' (or 'none' where supported). Unset => provider default.
    llm_reasoning_effort: str | None = None
    # Used after repeated 429/5xx on the primary model.
    llm_fallback_model: str | None = None
    # A second key, used when the first is rate limited (429). Model defaults to llm_model.
    llm_secondary_api_key: str | None = None
    llm_secondary_model: str | None = None
    # Per-million-token prices (USD) used only for the eval cost estimate.
    llm_input_price_per_mtok: float = 0.30
    llm_output_price_per_mtok: float = 2.50

    # --- Voice (speech-to-text and text-to-speech) ---
    voice_provider: str = "huggingface"
    stt_space_id: str = "Mike-Benis/maya-transcribe-stt"
    tts_space_id: str = "Mike-Benis/maya2-native-studio"
    hf_token: str = ""
    default_voice: str = "Ahana"
    default_language: Literal["english", "hinglish"] = "hinglish"
    voice_connect_timeout_seconds: float = 30.0
    voice_queue_timeout_seconds: float = 60.0
    stt_timeout_seconds: float = 120.0
    tts_timeout_seconds: float = 150.0
    warmup_timeout_seconds: float = 120.0

    # --- MCP ---
    # None => Genie reaches /mcp in-process over ASGI. Set to e.g. http://localhost:8000
    # to make Genie dial the MCP server over real HTTP instead.
    mcp_internal_base_url: str | None = None

    @field_validator("cors_origins")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
