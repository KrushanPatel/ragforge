# Configuration

All settings come from one place, `ragforge.config.Settings`. Each layer overrides
the one before it:

1. `configs/base.yaml`, the defaults shipped with the project.
2. `configs/<RAG_ENV>.yaml`, per environment. `RAG_ENV` defaults to `dev`.
3. A `.env` file in the working directory.
4. Environment variables named `RAGFORGE_<SETTING>`.

To read the YAML files from another folder, set `RAGFORGE_CONFIG_DIR`. Use an
absolute path, so it works from any working directory.

## Secrets

Secrets never go in YAML. The API key for Qdrant, the Postgres password and the LLM
API key come only from environment variables or `.env`. A YAML file that contains a
secret, or a URL with a user name or password in it, is rejected when the settings
load.

## Common settings

| Setting | Default | What it does |
|---|---|---|
| `embed_model` | `BAAI/bge-small-en-v1.5` | The embedding model |
| `chunk_tokens` | 400 | Largest chunk, in model tokens |
| `chunk_overlap_tokens` | 50 | Text repeated between neighbouring chunks |
| `top_k` | 5 | Passages retrieved per question |
| `qdrant_url` | `http://localhost:6333` | The Qdrant server |

An unknown key in a YAML file is an error, with a suggestion when the name is close
to a real one, so a typo can't silently fall back to a default.
