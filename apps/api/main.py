"""Entry point for uvicorn: ``uvicorn apps.api.main:app`` (see ``make api``)."""

from ragforge.api import create_app

app = create_app()
