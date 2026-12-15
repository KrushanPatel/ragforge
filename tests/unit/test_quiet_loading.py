"""Model loading stays quiet: no weights bar or HF_TOKEN nag, but downloads still show progress.

transformers and huggingface_hub come in through sentence-transformers. They're imported
inside the fixture, so collecting the other unit tests doesn't load them.
"""

import importlib
import logging
from collections.abc import Iterator
from types import ModuleType

import pytest

from ragforge.embeddings.sentence_transformers import HUB_HTTP_LOGGER, quiet_model_loading

NAG = (
    "Warning: You are sending unauthenticated requests to the HF Hub. "
    "Please set a HF_TOKEN to enable higher rate limits and faster downloads."
)


@pytest.fixture
def libs(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[ModuleType, ModuleType]]:
    """The two libraries, with their global bar and logger state put back afterwards."""
    import transformers.utils.logging

    # The bar helpers live here; huggingface_hub.utils only re-exports them lazily.
    hub_tqdm = importlib.import_module("huggingface_hub.utils.tqdm")
    # The Hub reads HF_HUB_DISABLE_PROGRESS_BARS once at import; act as if it's unset.
    monkeypatch.setattr(hub_tqdm, "HF_HUB_DISABLE_PROGRESS_BARS", None)
    bars_on = transformers.utils.logging.is_progress_bar_enabled()
    hub_bars_on = not hub_tqdm.are_progress_bars_disabled()
    logger = logging.getLogger(HUB_HTTP_LOGGER)
    saved_filters = list(logger.filters)
    yield hub_tqdm, transformers.utils.logging
    logger.filters[:] = saved_filters
    if bars_on:
        transformers.utils.logging.enable_progress_bar()  # turns Hub bars on too
    if not hub_bars_on:
        hub_tqdm.disable_progress_bars()


def _shown(message: str) -> bool:
    record = logging.LogRecord(HUB_HTTP_LOGGER, logging.WARNING, __file__, 0, message, None, None)
    return bool(logging.getLogger(HUB_HTTP_LOGGER).filter(record))


def test_hides_weights_bar_but_keeps_download_bar(libs: tuple[ModuleType, ModuleType]) -> None:
    hub_tqdm, tf_logging = libs
    quiet_model_loading()
    assert not tf_logging.is_progress_bar_enabled()
    assert not hub_tqdm.are_progress_bars_disabled()


def test_leaves_download_bar_off_if_the_user_turned_it_off(
    libs: tuple[ModuleType, ModuleType],
) -> None:
    hub_tqdm, _ = libs
    hub_tqdm.disable_progress_bars()
    quiet_model_loading()
    assert hub_tqdm.are_progress_bars_disabled()


def test_drops_only_the_token_nag_and_is_idempotent(libs: tuple[ModuleType, ModuleType]) -> None:
    filters = logging.getLogger(HUB_HTTP_LOGGER).filters
    before = len(filters)
    quiet_model_loading()
    quiet_model_loading()
    assert len(filters) == before + 1
    assert not _shown(NAG)
    assert _shown("Retrying in 1s [Retry 1/5].")
    assert _shown("Rate limited. Waiting 2s before retry [Retry 1/5].")


def test_hub_still_logs_through_the_filtered_logger() -> None:
    """Fails loudly if huggingface_hub moves this logger, so the filter would do nothing."""
    from huggingface_hub.utils import _http

    assert _http.logger.name == HUB_HTTP_LOGGER
