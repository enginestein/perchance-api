from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field can be overridden with an ACC_* env var."""

    model_config = SettingsConfigDict(env_prefix="ACC_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    db_path: str = "./data/perchance-chat.db"
    data_dir: str = "./data"
    api_key: str = ""

    headless: bool = False
    browser_offscreen: bool = False
    chrome_channel: str = "chrome"
    chrome_cdp_url: str = ""
    verify_timeout_seconds: int = 60
    generate_timeout_seconds: int = 180

    image_provider: Literal["perchance", "http"] = "perchance"
    image_api_url: str = ""
    image_api_key: str = ""
    image_timeout_seconds: int = 150

    @property
    def db_file(self) -> Path:
        return Path(self.db_path).expanduser().resolve()

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()


settings = Settings()
