"""Return the chunks closest to a question (exact cosine search).

Usage:
    python scripts/search.py "question" [--k 5] [--model BAAI/bge-base-en-v1.5] [--no-prefix]

The model revision and query prefix are read from the database, so the
question is embedded exactly like the stored chunks.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from db import DEFAULT_MODEL, connect, pick_device  # noqa: E402
from pgvector.psycopg import register_vector  # noqa: E402


def retrieve(question: str, k: int = 5, model_name: str = DEFAULT_MODEL,
             use_prefix: bool = True) -> dict:
    """Embed the question and return the k closest chunks with their metadata.

    Returns {"model", "revision", "prefix_used", "hits": [dict, ...]}.
    """
    conn = connect()
    register_vector(conn)
    row = conn.execute(
        "SELECT model_revision, dims, query_prefix FROM embedding_models WHERE model_name = %s",
        (model_name,)).fetchone()
    if row is None:
        raise SystemExit(f"ERROR no embeddings for {model_name}: run scripts/embed.py first")
    revision, dims, query_prefix = row
    prefix = query_prefix if use_prefix else ""

    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(model_name, revision=revision, device=pick_device())
    query = model.encode(prefix + question, normalize_embeddings=True, convert_to_numpy=True)
    assert query.shape == (dims,), query.shape

    # <=> is cosine distance; score = cosine similarity = 1 - distance.
    # The cast gives the untyped column a size, matching this model's vectors.
    cur = conn.execute(
        f"""SELECT c.chunk_id, c.doc_id, c.location, c.page_start, c.page_end, c.text,
                   d.title AS doc_title, d.doc_type, d.status, d.issue_date,
                   1 - (e.embedding::vector({dims}) <=> %s) AS score
            FROM embeddings e
            JOIN chunks c USING (chunk_id)
            JOIN documents d USING (doc_id)
            WHERE e.model_name = %s
            ORDER BY e.embedding::vector({dims}) <=> %s
            LIMIT %s""",
        (query, model_name, query, k))
    names = [d.name for d in cur.description]
    hits = [dict(zip(names, r)) for r in cur.fetchall()]
    conn.close()
    for h in hits:
        h["score"] = float(h["score"])
    return {"model": model_name, "revision": revision,
            "prefix_used": bool(prefix), "hits": hits}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--no-prefix", action="store_true",
                        help="embed the question without the model's query prefix")
    args = parser.parse_args()

    r = retrieve(args.question, args.k, args.model, use_prefix=not args.no_prefix)
    print(f"Q: {args.question}")
    print(f"   model {r['model']}@{r['revision'][:12]}, "
          f"prefix {'on' if r['prefix_used'] else 'off'}")
    for rank, h in enumerate(r["hits"], 1):
        snippet = " ".join(h["text"].split())[:200]
        print(f"{rank}. {h['score']:.4f}  {h['chunk_id']}  {h['location']}  "
              f"[{h['doc_type']}/{h['status']}]")
        print(f"   {snippet}")


if __name__ == "__main__":
    main()
