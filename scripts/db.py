"""Shared helpers: database connection and known embedding models."""
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from pgvector.psycopg import register_vector

SCHEMA = Path("db/schema.sql")

# Embedding models, each pinned to a Hugging Face commit for reproducibility.
# query_prefix comes from the model card; passages get no prefix.
MODELS = {
    "BAAI/bge-base-en-v1.5": {
        "revision": "a5beb1e3e68b9ab74eb54cfd186867f64f240e1a",
        "query_prefix": "Represent this sentence for searching relevant passages: ",
    },
}
DEFAULT_MODEL = "BAAI/bge-base-en-v1.5"


def connect() -> psycopg.Connection:
    """Open a connection using the credentials in .env."""
    load_dotenv()
    try:
        conn = psycopg.connect(
            host=os.environ["POSTGRES_HOST"],
            port=os.environ["POSTGRES_PORT"],
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            dbname=os.environ["POSTGRES_DB"],
        )
    except KeyError as e:
        raise SystemExit(f"ERROR missing {e.args[0]} in .env (see .env.example)")
    return conn


def apply_schema(conn: psycopg.Connection) -> None:
    """Create missing tables (the schema is idempotent), then enable vectors."""
    conn.execute(SCHEMA.read_text(encoding="utf-8"))
    register_vector(conn)


def pick_device() -> str:
    import torch
    return "cuda" if torch.cuda.is_available() else "cpu"
