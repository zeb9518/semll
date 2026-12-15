from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", case_sensitive=False, env_ignore_empty=True
    )

    app_env: Literal["development", "test", "production"] = "development"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None
    enable_live_model: bool = False
    model_name: str | None = None
    model_api_key: SecretStr | None = None
    model_base_url: str | None = None
    model_settings_path: str = ".data/model.credentials.json"
    model_timeout_seconds: float = Field(default=30, gt=0, le=120)
    enable_collector: bool = False
    enable_worker: bool = False
    tg_api_id: int | None = None
    tg_api_hash: SecretStr | None = None
    tg_session_path: str = ".data/telegram"
    tg_chat_ids: list[int] = []
    telegram_request_timeout_seconds: float = Field(default=20, gt=0, le=60)
    telegram_login_code_ttl_seconds: int = Field(default=300, ge=60, le=900)
    stream_name: str = "smell:messages"
    stream_group: str = "smell:workers"

    @field_validator("model_base_url", mode="before")
    @classmethod
    def empty_url(cls, value: str | None) -> str | None:
        return value or None

    @property
    def live_model_configured(self) -> bool:
        return bool(self.enable_live_model and self.model_name and self.model_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
