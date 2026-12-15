"""ragforge CLI. Embedded mode: index and ask over local docs, with no server or API key."""

import os
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError
from rich.console import Console
from rich.markup import escape

from ragforge.config import ConfigError, Settings
from ragforge.embeddings import Embedder, SentenceTransformerEmbedder
from ragforge.generation import ChatClient, LLMError, answer
from ragforge.retrieval import Hit, LocalQdrantIndex, SyncReport

app = typer.Typer(
    help="Ask questions over your own docs, with cited passages.", no_args_is_help=True
)
console = Console()
err = Console(stderr=True)

PathArg = Annotated[
    Path, typer.Argument(exists=True, help="Folder (or file) of Markdown/text docs.")
]


def load_settings() -> Settings:
    """Settings.load(), with a bad config reported as one line (exit 2), not a traceback."""
    try:
        return Settings.load()
    except ConfigError as e:
        message = str(e)
    except UnicodeDecodeError:  # only .env is left: _read_yaml handles configs/*.yaml
        message = ".env could not be read as UTF-8 text"
    except SettingsError as e:  # e.g. a list-valued env var that isn't JSON; names no value
        message = str(e)
    except ValidationError as e:
        first = e.errors()[0]  # never echo the input: it may come from a secret env var
        more = f" (and {e.error_count() - 1} more)" if e.error_count() > 1 else ""
        message = f"invalid setting {'.'.join(map(str, first['loc']))}: {first['msg']}{more}"
    err.print(f"[red]Config error:[/] {escape(message)}", highlight=False, soft_wrap=True)
    raise typer.Exit(2)


def make_embedder(settings: Settings) -> Embedder:
    return SentenceTransformerEmbedder(settings.embed_model, settings.embed_query_prefix)


def make_llm(settings: Settings) -> ChatClient | None:
    """The chat client, or None when answers are off (base URL or model unset)."""
    if not (settings.llm_base_url and settings.llm_model):
        return None
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    return ChatClient(settings.llm_base_url, settings.llm_model, key, settings.llm_timeout)


def _llm_hint(settings: Settings) -> str:
    missing = [
        f"RAGFORGE_LLM_{name.upper()}"
        for name in ("base_url", "model")
        if not getattr(settings, f"llm_{name}")
    ]
    example = "" if settings.llm_base_url else " (Ollama: http://localhost:11434/v1)"
    return f"Tip: set {' and '.join(missing)}{example} to also get a cited answer."


def _print_answer(llm: ChatClient, question: str, hits: list[Hit]) -> None:
    """Print a cited answer above the passages. A failure is one line, never a traceback."""
    try:
        result = answer(llm, question, hits)
    except LLMError as e:
        err.print(f"[red]LLM answer failed:[/] {escape(str(e))}", highlight=False, soft_wrap=True)
        return
    console.print(f"[bold]Answer[/] [dim]({escape(llm.model)})[/]", highlight=False)
    console.print(result.text, markup=False, highlight=False)
    if result.dropped:
        numbers = ", ".join(map(str, sorted(set(result.dropped))))
        err.print(f"[dim]Removed citations to sources that weren't retrieved: {numbers}[/]")
    if not result.cited:
        err.print("[dim]This answer cites none of the passages below.[/]")
    console.print()


def _display(path: str | Path) -> str:
    """A path for Rich markup: relative when under the working dir, and escaped."""
    try:
        rel = os.path.relpath(path)
    except ValueError:  # Windows: path and working dir are on different drives
        return escape(str(path))
    return escape(str(path) if Path(rel).parts[0] == os.pardir else rel)


def _sync(index: LocalQdrantIndex, path: Path, settings: Settings) -> SyncReport:
    report = index.sync(path, settings.chunk_chars, settings.chunk_overlap_lines)
    for skipped in report.skipped:
        console.print(f"[yellow]skipped (not UTF-8):[/] {_display(skipped)}")
    if not (report.indexed or report.unchanged):
        if report.skipped:
            console.print(
                f"[red]No UTF-8 .md, .markdown or .txt files under {_display(path)} "
                f"({len(report.skipped)} skipped as not UTF-8)[/]"
            )
        else:
            console.print(f"[red]No .md, .markdown or .txt files found under {_display(path)}[/]")
        raise typer.Exit(1)
    return report


@app.command()
def index(path: PathArg) -> None:
    """Index Markdown and text files under PATH into the local store."""
    settings = load_settings()
    with LocalQdrantIndex(settings.index_dir, make_embedder(settings)) as idx:
        report = _sync(idx, path, settings)
        console.print(
            f"Indexed {len(report.indexed)} file(s), {report.unchanged} unchanged, "
            f"{len(report.removed)} removed. "
            f"{idx.count(str(path.resolve()))} chunks in {escape(str(settings.index_dir))}/"
        )


@app.command()
def ask(path: PathArg, question: str) -> None:
    """Index PATH if needed, then print the passages that best answer QUESTION.

    With RAGFORGE_LLM_BASE_URL and RAGFORGE_LLM_MODEL set, also write an answer that
    cites those passages by number.
    """
    settings = load_settings()
    embedder = make_embedder(settings)
    with LocalQdrantIndex(settings.index_dir, embedder) as idx:
        _sync(idx, path, settings)
        hits = idx.search(embedder.embed_query(question), settings.top_k, str(path.resolve()))
    llm = make_llm(settings)
    if llm and hits:
        _print_answer(llm, question, hits)
    for rank, hit in enumerate(hits, 1):
        console.print(
            f"[bold]{rank}. {_display(hit.path)}:{hit.start_line}-{hit.end_line}[/]"
            f"  [dim]({hit.score:.2f})[/]",
            highlight=False,
        )
        console.print(hit.text.strip(), markup=False, highlight=False)
        console.print()
    if llm is None:
        err.print(f"[dim]{_llm_hint(settings)}[/]", highlight=False)


def main() -> None:
    app()
