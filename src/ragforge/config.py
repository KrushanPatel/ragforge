"""Settings: configs/base.yaml, then configs/<RAG_ENV>.yaml, then env vars and ``.env``.

The YAML files are read from configs/ in the working directory, or from
RAGFORGE_CONFIG_DIR when set (an absolute path lets the API and containers find them
from any working directory; a relative one is resolved against the working directory).

Each layer overrides the one before it. ``Settings.load()`` reads all of them;
``Settings()`` reads env vars and ``.env`` only. Secrets come only from env vars.
An empty env var counts as unset, so to clear a value set in YAML, change the YAML.
"""

import re
from contextvars import ContextVar
from difflib import get_close_matches
from pathlib import Path
from typing import Any, Self, get_args

import yaml
from pydantic import Field, SecretStr, ValidationError
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
)

CONFIG_DIR = Path("configs")
DEFAULT_ENV = "dev"
# RAG_ENV names a file in configs/, so allow no path separators or dots.
ENV_NAME = re.compile(r"[A-Za-z0-9_-]+")
# "scheme://user:pass@" in a URL: a password, so it belongs in an env var, not in YAML.
# Up to the first "/", "?" or "#", so a password with spaces is caught too.
URL_USERINFO = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*@")

# The YAML layers of the load() call in progress, highest priority first.
_yaml_layers: ContextVar[tuple[dict[str, Any], ...]] = ContextVar("_yaml_layers", default=())


class ConfigError(ValueError):
    """A config file is missing, malformed, or holds a key it must not."""


class _Env(BaseSettings):
    """What load() needs before reading YAML, from the environment or ``.env``.

    Not Settings fields, because YAML can't choose which YAML to read.
    """

    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")
    rag_env: str | None = None
    ragforge_config_dir: Path | None = None


class Settings(BaseSettings):
    # An empty value (RAGFORGE_TOP_K=, as in .env.example) means "not set", not "".
    model_config = SettingsConfigDict(
        env_prefix="RAGFORGE_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    embed_model: str = "BAAI/bge-small-en-v1.5"
    # bge v1.5 retrieves a little better when short queries carry this instruction.
    embed_query_prefix: str = "Represent this sentence for searching relevant passages: "
    index_dir: Path = Path(".ragforge")
    top_k: int = Field(default=5, ge=1)
    chunk_chars: int = Field(default=800, ge=100)
    chunk_overlap_lines: int = Field(default=2, ge=0)
    # Ingest (production path): chunk size and overlap in the embedding model's tokens.
    # The PRD's starting range is 300-800 tokens with 10-15% overlap; bge-small reads
    # at most 510 text tokens, so 400 leaves headroom.
    chunk_tokens: int = Field(default=400, ge=1)
    chunk_overlap_tokens: int = Field(default=50, ge=0)
    # Optional OpenAI-compatible chat endpoint. `ask` writes a cited answer only when
    # both the base URL and the model are set; otherwise it prints passages alone.
    llm_base_url: str | None = None  # e.g. http://localhost:11434/v1 for Ollama
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_timeout: float = Field(default=60.0, gt=0)
    # Services of the production stack (`make up` starts them locally). The URLs carry
    # no credentials: the API key and the database password come only from env vars.
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None
    # No user in the URL either: a token can sit in the user part, so YAML rejects any.
    database_url: str = "postgresql://localhost:5432/ragforge"
    database_user: str = "ragforge"
    database_password: SecretStr | None = None

    @classmethod
    def load(cls, env: str | None = None, config_dir: Path | None = None) -> Self:
        """Merge base.yaml, then <env>.yaml, then env vars and ``.env``.

        env defaults to RAG_ENV, then to "dev". config_dir defaults to
        RAGFORGE_CONFIG_DIR, then to configs/ in the working directory. Missing files
        are skipped, except the file for an environment that was asked for explicitly.
        """
        pre = _Env()
        if config_dir is None and pre.ragforge_config_dir is not None:
            config_dir = pre.ragforge_config_dir
            if not config_dir.is_dir():
                raise ConfigError(f"RAGFORGE_CONFIG_DIR={config_dir} is not a folder")
        config_dir = config_dir or CONFIG_DIR
        explicit = env or pre.rag_env
        if explicit and not ENV_NAME.fullmatch(explicit):
            raise ConfigError(f"RAG_ENV={explicit!r} must be a name like dev, staging or prod")
        env_file = config_dir / f"{explicit or DEFAULT_ENV}.yaml"
        if explicit and not env_file.is_file():
            raise ConfigError(f"RAG_ENV={explicit} but {env_file} does not exist")
        layers = (_read_yaml(cls, env_file), _read_yaml(cls, config_dir / "base.yaml"))
        token = _yaml_layers.set(layers)
        try:
            return cls()
        finally:
            _yaml_layers.reset(token)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        yaml_sources = (InitSettingsSource(settings_cls, layer) for layer in _yaml_layers.get())
        return init_settings, env_settings, dotenv_settings, *yaml_sources, file_secret_settings


def _read_yaml(settings_cls: type[Settings], path: Path) -> dict[str, Any]:
    """Read one YAML layer: {} if missing; only known, non-secret keys allowed."""
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{path} could not be read as UTF-8 text") from None
    except yaml.YAMLError as e:
        # Report only the position: the parser's own message can quote the file's text.
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ConfigError(f"{path} is not valid YAML{where}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a mapping of setting: value")
    fields = settings_cls.model_fields
    for key in data:
        if key not in fields:
            # Echo the key only when it is a likely typo: an odd key may be a pasted secret.
            match = get_close_matches(str(key), fields, n=1)
            if match:
                raise ConfigError(f"{path}: unknown setting {key!r} (did you mean {match[0]}?)")
            raise ConfigError(f"{path}: unknown setting; valid: {', '.join(fields)}")
        if _is_secret(fields[key]):
            raise ConfigError(
                f"{path}: {key} is a secret; set RAGFORGE_{key.upper()} in the environment"
            )
        # Every field is a scalar today; a list or dict field would need a recursive check.
        if isinstance(data[key], str) and URL_USERINFO.search(data[key]):
            raise ConfigError(
                f"{path}: {key} holds a URL with credentials; "
                f"set RAGFORGE_{key.upper()} in the environment"
            )
    return data


def _is_secret(field: FieldInfo) -> bool:
    """True for a SecretStr field, optional (SecretStr | None) or not."""
    return SecretStr in (field.annotation, *get_args(field.annotation))


def load_checked() -> Settings:
    """``Settings.load()``, with every way it can fail raised as a ``ConfigError`` whose
    message is one line and safe to print. The CLI and ``make migrate`` use it."""
    try:
        return Settings.load()
    except ConfigError:
        raise
    except UnicodeDecodeError:  # only .env is left: _read_yaml handles configs/*.yaml
        raise ConfigError(".env could not be read as UTF-8 text") from None
    except SettingsError as e:  # e.g. a list-valued env var that isn't JSON; names no value
        raise ConfigError(str(e)) from None
    except ValidationError as e:
        first = e.errors()[0]  # never echo the input: it may come from a secret env var
        more = f" (and {e.error_count() - 1} more)" if e.error_count() > 1 else ""
        where = ".".join(map(str, first["loc"]))
        raise ConfigError(f"invalid setting {where}: {first['msg']}{more}") from None
