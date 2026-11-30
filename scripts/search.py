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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--no-prefix", action="store_true",
                        help="embed the question without the model's query prefix")
    args = parser.parse_args()

    conn = connect()
    register_vector(conn)
    row = conn.execute(
        "SELECT model_revision, dims, query_prefix FROM embedding_models WHERE model_name = %s",
        (args.model,)).fetchone()
    if row is None:
        raise SystemExit(f"ERROR no embeddings for {args.model}: run scripts/embed.py first")
    revision, dims, query_prefix = row
    prefix = "" if args.no_prefix else query_prefix

    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(args.model, revision=revision, device=pick_device())
    query = model.encode(prefix + args.question, normalize_embeddings=True,
                         convert_to_numpy=True)
    assert query.shape == (dims,), query.shape

    # <=> is cosine distance; score = cosine similarity = 1 - distance.
    # The cast gives the untyped column a size, matching this model's vectors.
    rows = conn.execute(
        f"""SELECT c.chunk_id, c.location, d.doc_type, d.status, c.text,
                   1 - (e.embedding::vector({dims}) <=> %s) AS score
            FROM embeddings e
            JOIN chunks c USING (chunk_id)
            JOIN documents d USING (doc_id)
            WHERE e.model_name = %s
            ORDER BY e.embedding::vector({dims}) <=> %s
            LIMIT %s""",
        (query, args.model, query, args.k)).fetchall()
    conn.close()

    print(f"Q: {args.question}")
    print(f"   model {args.model}@{revision[:12]}, prefix {'off' if args.no_prefix else 'on'}")
    for rank, (chunk_id, location, doc_type, status, text, score) in enumerate(rows, 1):
        snippet = " ".join(text.split())[:200]
        print(f"{rank}. {score:.4f}  {chunk_id}  {location}  [{doc_type}/{status}]")
        print(f"   {snippet}")


if __name__ == "__main__":
    main()
