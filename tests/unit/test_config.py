"""Layered config: configs/base.yaml -> configs/<RAG_ENV>.yaml -> env vars (Task 1a)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

import ragforge
from ragforge.config import ConfigError, Settings

REPO = Path(__file__).parent.parent.parent
runner = CliRunner()


@pytest.fixture
def configs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None) -> Path:
    """An empty configs/ dir in a clean cwd, with no RAG_ENV or RAGFORGE_* env vars."""
    monkeypatch.chdir(tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    return configs


def test_without_config_files_load_gives_the_defaults(configs: Path) -> None:
    assert Settings.load() == Settings()


def test_base_yaml_overrides_a_default(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")

    assert Settings.load().top_k == 3


def test_env_yaml_overrides_base_yaml(configs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (configs / "base.yaml").write_text("top_k: 3\nchunk_chars: 500\n")
    (configs / "staging.yaml").write_text("top_k: 7\n")
    monkeypatch.setenv("RAG_ENV", "staging")

    settings = Settings.load()

    assert settings.top_k == 7
    assert settings.chunk_chars == 500  # keys the env file leaves out still come from base


def test_env_var_overrides_env_yaml(configs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")
    (configs / "staging.yaml").write_text("top_k: 7\n")
    monkeypatch.setenv("RAG_ENV", "staging")
    monkeypatch.setenv("RAGFORGE_TOP_K", "9")

    assert Settings.load().top_k == 9


def test_every_layer_overrides_the_one_below(
    configs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each layer sets one more field than the layer above it, so every field shows which
    # layer won: base < staging.yaml < .env < env var.
    (configs / "base.yaml").write_text(
        "top_k: 1\nchunk_chars: 101\nllm_model: base\nllm_timeout: 1\n"
    )
    (configs / "staging.yaml").write_text("chunk_chars: 102\nllm_model: staging\nllm_timeout: 2\n")
    Path(".env").write_text("RAG_ENV=staging\nRAGFORGE_LLM_MODEL=dotenv\nRAGFORGE_LLM_TIMEOUT=3\n")
    monkeypatch.setenv("RAGFORGE_LLM_TIMEOUT", "4")

    settings = Settings.load()

    assert (settings.top_k, settings.chunk_chars) == (1, 102)
    assert (settings.llm_model, settings.llm_timeout) == ("dotenv", 4)


def test_dotenv_file_overrides_yaml(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")
    Path(".env").write_text("RAGFORGE_TOP_K=4\n")

    assert Settings.load().top_k == 4


def test_rag_env_defaults_to_dev(configs: Path) -> None:
    (configs / "dev.yaml").write_text("top_k: 2\n")

    assert Settings.load().top_k == 2


def test_rag_env_can_come_from_dotenv(configs: Path) -> None:
    (configs / "staging.yaml").write_text("top_k: 7\n")
    Path(".env").write_text("RAG_ENV=staging\n")

    assert Settings.load().top_k == 7


def test_env_argument_overrides_rag_env(configs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (configs / "prod.yaml").write_text("top_k: 8\n")
    monkeypatch.setenv("RAG_ENV", "staging")

    assert Settings.load(env="prod").top_k == 8


def test_explicit_env_without_a_file_is_an_error(
    configs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_ENV", "stagng")

    with pytest.raises(ConfigError, match=r"RAG_ENV=stagng.*stagng\.yaml"):
        Settings.load()


@pytest.mark.parametrize("key", ["llm_api_key", "qdrant_api_key", "database_password"])
def test_secret_in_yaml_is_rejected_without_echoing_it(configs: Path, key: str) -> None:
    (configs / "base.yaml").write_text(f"{key}: sk-hunter2\n")

    with pytest.raises(ConfigError, match=rf"base\.yaml.*{key}") as exc:
        Settings.load()

    assert "hunter2" not in str(exc.value)
    assert f"RAGFORGE_{key.upper()}" in str(exc.value)  # says where it belongs instead


def test_database_url_with_a_password_in_yaml_is_rejected(configs: Path) -> None:
    (configs / "base.yaml").write_text("database_url: postgresql://app:hunter2@db/rag\n")

    with pytest.raises(ConfigError, match=r"database_url.*RAGFORGE_DATABASE_URL") as exc:
        Settings.load()

    assert "hunter2" not in str(exc.value)


def test_service_urls_default_to_the_local_compose_stack(configs: Path) -> None:
    settings = Settings.load()

    assert settings.qdrant_url == "http://localhost:6333"
    assert settings.database_url == "postgresql://localhost:5432/ragforge"
    assert settings.database_user == "ragforge"
    assert settings.qdrant_api_key is None
    assert settings.database_password is None


def test_service_secrets_come_from_the_environment(
    configs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_DATABASE_PASSWORD", "hunter2")

    password = Settings.load().database_password

    assert password is not None and password.get_secret_value() == "hunter2"
    assert "hunter2" not in repr(Settings.load())


@pytest.mark.parametrize(
    "url",
    [
        "http://user:hunter2@host/v1",
        "postgresql://app:hunter2@db:5432/rag",
        "https://hunter2@h",
        "http://u:pa hunter2@h/v1",
    ],
)
def test_url_with_credentials_in_yaml_is_rejected_without_echoing_it(
    configs: Path, url: str
) -> None:
    (configs / "base.yaml").write_text(f"llm_base_url: {url}\n")

    with pytest.raises(
        ConfigError, match=r"base\.yaml.*llm_base_url.*RAGFORGE_LLM_BASE_URL"
    ) as exc:
        Settings.load()

    assert "hunter2" not in str(exc.value)


def test_url_without_credentials_in_yaml_is_fine(configs: Path) -> None:
    (configs / "base.yaml").write_text("llm_base_url: http://localhost:11434/v1?x=a@b\n")

    assert Settings.load().llm_base_url == "http://localhost:11434/v1?x=a@b"


def test_url_with_credentials_is_fine_from_the_environment(
    configs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_LLM_BASE_URL", "http://user:pw@host/v1")

    assert Settings.load().llm_base_url == "http://user:pw@host/v1"


@pytest.mark.parametrize("name", ["../outside/evil", "/etc/evil", "a/b", "dev.yaml", ".."])
def test_rag_env_must_be_a_plain_name(
    configs: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    (configs.parent / "outside").mkdir()
    (configs.parent / "outside" / "evil.yaml").write_text("top_k: 3\n")
    monkeypatch.setenv("RAG_ENV", name)

    with pytest.raises(ConfigError, match="RAG_ENV"):
        Settings.load()


def test_unknown_key_in_yaml_is_rejected_with_a_suggestion(configs: Path) -> None:
    (configs / "base.yaml").write_text("top-k: 3\n")

    with pytest.raises(ConfigError, match=r"base\.yaml.*'top-k'.*did you mean top_k"):
        Settings.load()


def test_unknown_key_that_looks_nothing_like_a_setting_is_not_echoed(configs: Path) -> None:
    (configs / "base.yaml").write_text("sk-hunter2: 1\n")  # a pasted secret, as a key

    with pytest.raises(ConfigError, match=r"base\.yaml.*unknown setting") as exc:
        Settings.load()

    assert "hunter2" not in str(exc.value)


def test_yaml_that_is_not_a_mapping_is_rejected(configs: Path) -> None:
    (configs / "base.yaml").write_text("- top_k\n- 3\n")

    with pytest.raises(ConfigError, match=r"base\.yaml"):
        Settings.load()


def test_malformed_yaml_names_the_file_but_not_its_contents(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: [3\nllm_model: hunter2\n")

    with pytest.raises(ConfigError, match=r"base\.yaml") as exc:
        Settings.load()

    assert "hunter2" not in str(exc.value)
    assert "\n" not in str(exc.value)


@pytest.mark.parametrize("raw", [b"top_k: 3 # caf\xe9\n", b"\xff\xfe\x00t"])
def test_yaml_that_is_not_utf8_is_a_config_error(configs: Path, raw: bytes) -> None:
    (configs / "base.yaml").write_bytes(raw)

    with pytest.raises(ConfigError, match=r"base\.yaml.*UTF-8"):
        Settings.load()


def test_empty_yaml_file_is_fine(configs: Path) -> None:
    (configs / "base.yaml").write_text("# nothing set yet\n")

    assert Settings.load() == Settings()


def test_invalid_value_in_yaml_fails_validation(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: 0\n")

    with pytest.raises(ValidationError, match="top_k"):
        Settings.load()


# --- RAGFORGE_CONFIG_DIR ---


def test_config_dir_env_var_selects_the_config_folder(
    configs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")  # the cwd's configs/, not chosen
    elsewhere = tmp_path / "deploy" / "configs"
    elsewhere.mkdir(parents=True)
    (elsewhere / "base.yaml").write_text("top_k: 7\n")
    monkeypatch.setenv("RAGFORGE_CONFIG_DIR", str(elsewhere))

    assert Settings.load().top_k == 7


def test_config_dir_env_var_can_come_from_dotenv(configs: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "base.yaml").write_text("top_k: 7\n")
    Path(".env").write_text(f"RAGFORGE_CONFIG_DIR={elsewhere}\n")

    assert Settings.load().top_k == 7


def test_config_dir_argument_overrides_the_env_var(
    configs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")
    monkeypatch.setenv("RAGFORGE_CONFIG_DIR", str(tmp_path / "missing"))

    assert Settings.load(config_dir=configs).top_k == 3


def test_config_dir_env_var_pointing_at_no_folder_is_an_error(
    configs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_CONFIG_DIR", str(tmp_path / "typo"))

    with pytest.raises(ConfigError, match=r"RAGFORGE_CONFIG_DIR=.*typo.*not a folder"):
        Settings.load()


def test_without_config_dir_env_var_configs_is_relative_to_the_cwd(
    configs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")

    assert Settings.load().top_k == 3


def test_load_does_not_leak_yaml_into_plain_settings(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")
    Settings.load()

    assert Settings().top_k == 5


def test_shipped_configs_load_for_every_environment(configs: Path) -> None:
    # config_dir points at the repo, but cwd stays in tmp: a developer's own .env is not read.
    shipped = REPO / "configs"
    envs = sorted(f.stem for f in shipped.glob("*.yaml") if f.stem != "base")

    assert (shipped / "base.yaml").is_file()
    assert {"dev", "staging", "prod"} <= set(envs)
    for env in envs:
        Settings.load(env=env, config_dir=shipped)


def test_shipped_staging_config_differs_from_dev(configs: Path) -> None:
    shipped = REPO / "configs"

    assert Settings.load(env="staging", config_dir=shipped) != Settings.load(
        env="dev", config_dir=shipped
    )


def test_shipped_base_yaml_lists_every_setting_except_secrets() -> None:
    listed = set(yaml.safe_load((REPO / "configs" / "base.yaml").read_text()))
    secrets = {"llm_api_key", "qdrant_api_key", "database_password"}

    assert listed == set(Settings.model_fields) - secrets


def test_env_example_lists_every_env_var_with_no_values() -> None:
    entries = {}
    for line in (REPO / ".env.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            entries[name.strip()] = value.strip()

    expected = {"RAG_ENV", "RAGFORGE_CONFIG_DIR"} | {
        f"RAGFORGE_{name.upper()}" for name in Settings.model_fields
    }
    assert set(entries) == expected
    assert all(value == "" for value in entries.values()), entries


def test_env_example_copied_to_dotenv_as_is_changes_nothing(configs: Path) -> None:
    (configs / "base.yaml").write_text("top_k: 3\n")
    Path(".env").write_text((REPO / ".env.example").read_text())

    assert Settings.load().top_k == 3


# --- CLI ---


def test_ask_reads_the_layered_config(docs: Path) -> None:
    Path("configs").mkdir()
    Path("configs/base.yaml").write_text("top_k: 1\n")

    result = runner.invoke(ragforge.app, ["ask", "docs", "which environment variables prefix"])

    assert result.exit_code == 0, result.output
    assert "1. docs/" in result.output
    assert "2. docs/" not in result.output


def test_ask_reports_a_bad_config_dir_in_one_line(
    docs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_CONFIG_DIR", str(tmp_path / "typo"))

    result = runner.invoke(ragforge.app, ["ask", str(docs), "anything"])

    assert result.exit_code == 2
    assert "RAGFORGE_CONFIG_DIR" in result.output
    assert "Traceback" not in result.output


def test_ask_reports_a_bad_config_in_one_line(docs: Path) -> None:
    Path("configs").mkdir()
    Path("configs/base.yaml").write_text("llm_api_key: sk-hunter2\n")

    result = runner.invoke(ragforge.app, ["ask", "docs", "anything"])

    assert result.exit_code == 2
    assert "llm_api_key" in result.output
    assert "hunter2" not in result.output
    assert "Traceback" not in result.output
    assert result.output.strip().count("\n") == 0


def test_ask_reports_an_unreadable_config_in_one_line(docs: Path) -> None:
    Path("configs").mkdir()
    Path("configs/base.yaml").write_bytes(b"top_k: 3 # caf\xe9\n")

    result = runner.invoke(ragforge.app, ["ask", "docs", "anything"])

    assert result.exit_code == 2
    assert "base.yaml" in result.output
    assert result.output.strip().count("\n") == 0


def test_ask_reports_a_dotenv_that_is_not_utf8_in_one_line(docs: Path) -> None:
    Path(".env").write_bytes(b"RAGFORGE_TOP_K=3 # caf\xe9\n")

    result = runner.invoke(ragforge.app, ["ask", "docs", "anything"])

    assert result.exit_code == 2
    assert ".env" in result.output
    assert result.output.strip().count("\n") == 0


def test_ask_reports_an_invalid_config_value_in_one_line(docs: Path) -> None:
    Path("configs").mkdir()
    Path("configs/base.yaml").write_text("top_k: 0\n")

    result = runner.invoke(ragforge.app, ["ask", "docs", "anything"])

    assert result.exit_code == 2
    assert "top_k" in result.output
    assert result.output.strip().count("\n") == 0
