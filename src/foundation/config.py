"""Settings. Each one is read from an environment variable or from a file of the same name in
/run/secrets, which is how the containers receive passwords and keys."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from foundation.domain.plans import DOLLAR

SECRETS = Path("/run/secrets")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(secrets_dir=SECRETS if SECRETS.is_dir() else None, extra="ignore")

    environment: Literal["development", "production"] = "development"
    public_url: str = "http://127.0.0.1:8000"
    signups_open: bool = True
    reviewed_products: str = ""  # slugs, separated by commas

    db_host: str = "127.0.0.1"
    db_port: int = 5544
    db_name: str = "sql_guardian"
    db_user: str = "app"
    db_app_password: SecretStr = SecretStr("dev-app")
    db_owner_password: SecretStr = SecretStr("dev-owner")
    db_pool_size: int = 10
    redis_url: str = "redis://127.0.0.1:6380/0"
    redis_prefix: str = "sql_guardian"

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    mail_from: str = "no-reply@localhost"

    anthropic_api_key: SecretStr = SecretStr("")
    claude_model: str = "claude-opus-5-6"
    claude_max_tokens: int = 8000
    ai_monthly_limit_usd: float = 50  # for the whole service, across all customers

    worker_slots: int = 16
    metrics_port: int = 9100

    @model_validator(mode="after")
    def check_production(self) -> Self:
        if self.environment == "production":
            if not self.public_url.startswith("https://"):
                raise ValueError("PUBLIC_URL must start with https:// in production")
            if self.db_app_password.get_secret_value().startswith("dev-"):
                raise ValueError("Set a real database password in production")
            if not self.smtp_host:
                raise ValueError("SMTP_HOST is needed in production: sign-up sends a confirmation email")
        return self

    @property
    def database_url(self) -> str:
        return self._database_url("", self.db_user, self.db_app_password)

    @property
    def owner_database_url(self) -> str:
        """Used only for migrations. The owner role is not restricted by row-level security."""
        return self._database_url("+psycopg", "platform_owner", self.db_owner_password)

    def _database_url(self, driver: str, user: str, password: SecretStr) -> str:
        secret = quote(password.get_secret_value(), safe="")
        return f"postgresql{driver}://{user}:{secret}@{self.db_host}:{self.db_port}/{self.db_name}"

    def offers(self, slug: str, needs_review: str) -> bool:
        """Products that need an expert's approval stay off in production until it is recorded."""
        reviewed = {name.strip() for name in self.reviewed_products.split(",")}
        return not needs_review or self.environment == "development" or slug in reviewed

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def ai_monthly_limit_micros(self) -> int:
        return int(self.ai_monthly_limit_usd * DOLLAR)


@lru_cache
def get_settings() -> Settings:
    return Settings()
