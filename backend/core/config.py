from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EXPENSE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        str_strip_whitespace=True,
        frozen=True,
    )

    mode: Literal["live", "replay"] = "replay"
    data_dir: Path = Path("data")
    model: str = Field(default="cloud-base", min_length=1)
    vision_model: str = Field(default="qwen3-vl:2b-instruct", min_length=1)
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11583")

    @field_validator("ollama_url")
    @classmethod
    def local_only(cls, url: HttpUrl) -> HttpUrl:
        if url.host not in {"127.0.0.1", "localhost", "[::1]"} or url.username or url.password:
            raise ValueError("Ollama must use a loopback address without credentials")
        return url
