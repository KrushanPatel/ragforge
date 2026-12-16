# Frequently asked questions

## Why is the first run slow?

The first run downloads the embedding model. After that it loads from the local cache.

## Does re-running ingest create duplicates?

No. Each point's ID comes from the document's location, its content hash and the
chunk's position, so storing the same chunk again overwrites it. A document whose
content and chunk settings haven't changed is skipped without being embedded again.

## What happens when I edit a document?

Its content hash changes, so ingest drops that document's old chunks and stores the
new ones. Other documents are left alone.

## Which files does ingest read?

Files ending in `.md` or `.markdown`. It skips hidden folders such as `.git`, and it
skips files that are not valid UTF-8, listing each one it skipped.

## Can I use another embedding model?

Yes: set `embed_model`. Each model gets its own Qdrant collection, because vectors from
different models can't be compared. If a collection already exists with a different
vector size, ingest stops with an error instead of mixing them.

## Why does ingest refuse my chunk size?

A chunk can't be larger than the number of tokens the model reads at once; for
bge-small that is 510. Larger text would be silently cut off, so ingest refuses it.
