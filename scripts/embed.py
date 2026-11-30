"""Embed chunks and load documents, chunks and embeddings into PostgreSQL.

Usage:
    python scripts/embed.py [--model BAAI/bge-base-en-v1.5] [--batch-size 32]

Rerunning is safe: rows are upserted on their primary key, and chunks no
longer in data/chunks.jsonl are deleted (with their embeddings).
"""
import argparse
import csv
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from db import DEFAULT_MODEL, MODELS, apply_schema, connect, pick_device  # noqa: E402

CORPUS = Path("data/corpus.csv")
MANIFEST = Path("data/manifest.csv")
CHUNKS = Path("data/chunks.jsonl")

CHUNK_FIELDS = ["chunk_id", "doc_id", "section_id", "location", "title", "subpart",
                "chunk_index", "chunk_count", "page_start", "page_end",
                "source_sha256", "text", "embed_text", "char_count"]


def load_documents() -> list[dict]:
    """Corpus rows joined with the manifest's sha256."""
    with MANIFEST.open(encoding="utf-8") as f:
        manifest = {r["doc_id"]: r for r in csv.DictReader(f)}
    docs = []
    with CORPUS.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            m = manifest.get(r["doc_id"])
            # "skipped" = already downloaded earlier; the sha256 is still recorded.
            if m is None or m["status"] not in ("ok", "skipped") or not m["sha256"]:
                raise SystemExit(f"ERROR {r['doc_id']}: no successful download in {MANIFEST}")
            docs.append({
                "doc_id": r["doc_id"],
                "title": r["title"],
                "doc_type": r["doc_type"],
                "status": r["status"],
                "issue_date": r["issue_date"] or None,
                "landing_url": r["landing_url"] or None,
                "source_sha256": m["sha256"],
            })
    return docs


def load_chunks(docs: list[dict]) -> list[dict]:
    sha = {d["doc_id"]: d["source_sha256"] for d in docs}
    chunks = [json.loads(line) for line in CHUNKS.open(encoding="utf-8")]
    unknown = {c["doc_id"] for c in chunks} - sha.keys()
    if unknown:
        raise SystemExit(f"ERROR chunks reference documents not in {CORPUS}: {sorted(unknown)}")
    # Chunks must come from the file version recorded in the manifest.
    stale = sorted({c["doc_id"] for c in chunks if c["source_sha256"] != sha[c["doc_id"]]})
    if stale:
        raise SystemExit(f"ERROR chunks built from another file version: {stale}")
    return chunks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--revision", help="Hugging Face commit hash (default: pinned in db.py)")
    parser.add_argument("--query-prefix", help="query prefix (default: from db.py)")
    parser.add_argument("--batch-size", type=int, default=32)
    args = parser.parse_args()

    known = MODELS.get(args.model, {})
    revision = args.revision or known.get("revision")
    query_prefix = args.query_prefix if args.query_prefix is not None else known.get("query_prefix")
    if not revision or query_prefix is None:
        raise SystemExit(f"ERROR {args.model} is not in db.MODELS: "
                         "pass --revision and --query-prefix, or add it there")

    docs = load_documents()
    chunks = load_chunks(docs)

    # Fail fast if the database is unreachable, before the slow part.
    conn = connect()
    apply_schema(conn)
    conn.commit()

    from sentence_transformers import SentenceTransformer

    device = pick_device()
    t0 = time.time()
    model = SentenceTransformer(args.model, revision=revision, device=device)
    dims = model.get_embedding_dimension()
    max_tokens = model.max_seq_length
    print(f"Model {args.model}@{revision[:12]} on {device}: {dims} dims, "
          f"max {max_tokens} tokens")

    # Token counts with the model's own tokenizer, special tokens included,
    # no truncation: anything over max_tokens would be silently cut.
    texts = [c["embed_text"] for c in chunks]
    n_tokens = [len(ids) for ids in
                model.tokenizer(texts, add_special_tokens=True, truncation=False,
                                verbose=False)["input_ids"]]
    over = [(c["chunk_id"], n) for c, n in zip(chunks, n_tokens) if n > max_tokens]
    for chunk_id, n in over:
        print(f"WARNING {chunk_id}: {n} tokens > {max_tokens}, would be truncated")
    longest = max(range(len(chunks)), key=n_tokens.__getitem__)
    print(f"Tokens per chunk: max {n_tokens[longest]} ({chunks[longest]['chunk_id']}), "
          f"mean {sum(n_tokens) / len(n_tokens):.0f}, over limit: {len(over)}")

    vectors = model.encode(texts, batch_size=args.batch_size, normalize_embeddings=True,
                           convert_to_numpy=True, show_progress_bar=True)
    norms = np.linalg.norm(vectors, axis=1)
    assert vectors.shape == (len(chunks), dims), vectors.shape
    assert np.allclose(norms, 1.0, atol=1e-3), (norms.min(), norms.max())
    t_embed = time.time() - t0

    # One transaction: all or nothing.
    with conn.transaction():
        cur = conn.cursor()
        cur.executemany(
            """INSERT INTO documents (doc_id, title, doc_type, status, issue_date,
                                      landing_url, source_sha256)
               VALUES (%(doc_id)s, %(title)s, %(doc_type)s, %(status)s, %(issue_date)s,
                       %(landing_url)s, %(source_sha256)s)
               ON CONFLICT (doc_id) DO UPDATE SET
                   title = EXCLUDED.title, doc_type = EXCLUDED.doc_type,
                   status = EXCLUDED.status, issue_date = EXCLUDED.issue_date,
                   landing_url = EXCLUDED.landing_url,
                   source_sha256 = EXCLUDED.source_sha256""",
            docs)

        cols = ", ".join(CHUNK_FIELDS)
        vals = ", ".join(f"%({f})s" for f in CHUNK_FIELDS)
        updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in CHUNK_FIELDS if f != "chunk_id")
        cur.executemany(
            f"INSERT INTO chunks ({cols}) VALUES ({vals}) "
            f"ON CONFLICT (chunk_id) DO UPDATE SET {updates}",
            [{f: c[f] for f in CHUNK_FIELDS} for c in chunks])

        cur.execute("DELETE FROM chunks WHERE chunk_id <> ALL(%s)",
                    ([c["chunk_id"] for c in chunks],))
        n_deleted = cur.rowcount

        cur.execute(
            """INSERT INTO embedding_models (model_name, model_revision, dims,
                                             query_prefix, max_tokens)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (model_name) DO UPDATE SET
                   model_revision = EXCLUDED.model_revision, dims = EXCLUDED.dims,
                   query_prefix = EXCLUDED.query_prefix,
                   max_tokens = EXCLUDED.max_tokens""",
            (args.model, revision, dims, query_prefix, max_tokens))

        cur.executemany(
            """INSERT INTO embeddings (chunk_id, model_name, model_revision, dims,
                                       embedding, embedded_at)
               VALUES (%s, %s, %s, %s, %s, now())
               ON CONFLICT (chunk_id, model_name) DO UPDATE SET
                   model_revision = EXCLUDED.model_revision, dims = EXCLUDED.dims,
                   embedding = EXCLUDED.embedding, embedded_at = EXCLUDED.embedded_at""",
            [(c["chunk_id"], args.model, revision, dims, v)
             for c, v in zip(chunks, vectors)])

        cur.execute("SELECT count(*) FROM embeddings WHERE model_name = %s", (args.model,))
        n_emb = cur.fetchone()[0]
        if n_emb != len(chunks):
            raise SystemExit(f"ERROR {n_emb} embeddings for {len(chunks)} chunks")
    conn.close()

    print(f"Loaded {len(docs)} documents, {len(chunks)} chunks, {n_emb} embeddings "
          f"({args.model}); stale chunks deleted: {n_deleted}")
    print(f"Embedding time {t_embed:.1f}s on {device}, total {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
