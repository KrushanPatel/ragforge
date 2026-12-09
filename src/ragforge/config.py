"""Settings, read from env vars (prefix ``RAGFORGE_``) and ``.env``.

Task 1a layers YAML files on top of this class; keep it the single config entry point.
"""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAGFORGE_", env_file=".env", extra="ignore")

    embed_model: str = "BAAI/bge-small-en-v1.5"
    # bge v1.5 retrieves a little better when short queries carry this instruction.
    embed_query_prefix: str = "Represent this sentence for searching relevant passages: "
    index_dir: Path = Path(".ragforge")
    top_k: int = Field(default=5, ge=1)
    chunk_chars: int = Field(default=800, ge=100)
    chunk_overlap_lines: int = Field(default=2, ge=0)
    # Optional OpenAI-compatible chat endpoint. `ask` writes a cited answer only when
    # both the base URL and the model are set; otherwise it prints passages alone.
    llm_base_url: str | None = None  # e.g. http://localhost:11434/v1 for Ollama
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_timeout: float = Field(default=60.0, gt=0)
