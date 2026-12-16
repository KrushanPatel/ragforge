"""Entry point for ``make ingest``: ``python -m apps.ingestion.cli <source>``."""

from ragforge.ingest import app

if __name__ == "__main__":
    app()
