"""إعدادات المشروع — تُقرأ من متغيرات البيئة وملف .env فقط."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Telegram ──
    bot_token: str = ""
    owner_id: int = 0

    # ── Infrastructure ──
    database_url: str = "sqlite+aiosqlite:///./data/majlis.db"
    redis_url: str = ""

    # ── OpenAI ──
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    ai_enabled: bool = True
    ai_daily_limit_per_user: int = 30

    # ── Gemini (مساعد المنصة على الويب) ──
    gemini_api_key: str = ""
    google_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"

    # ── Webhook ──
    webhook_enabled: bool = False
    webhook_base_url: str = ""
    webhook_path: str = "/webhook"
    webhook_secret: str = ""
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8080

    # ── Defaults ──
    default_timezone: str = "Asia/Riyadh"
    default_city: str = "مكة المكرمة"
    default_country: str = "SA"

    # ── Behaviour ──
    rate_limit_per_minute: int = 25
    ads_enabled: bool = False

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def ai_ready(self) -> bool:
        return bool(self.openai_api_key) and self.ai_enabled


@lru_cache
def get_settings() -> Settings:
    return Settings()
