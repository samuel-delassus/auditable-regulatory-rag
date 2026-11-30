-- Schema for chunks and their embeddings. Idempotent: safe to run again.
-- Several embedding models can coexist, each with its own vector size.

CREATE EXTENSION IF NOT EXISTS vector;

-- One row per corpus document (data/corpus.csv + data/manifest.csv).
CREATE TABLE IF NOT EXISTS documents (
    doc_id        text PRIMARY KEY,
    title         text NOT NULL,
    doc_type      text NOT NULL,
    status        text NOT NULL,
    -- Partial dates allowed: YYYY, YYYY-MM or YYYY-MM-DD.
    issue_date    text CHECK (issue_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
    landing_url   text,
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    -- Binding (regulation) vs. non-binding (guidance, final or draft).
    CONSTRAINT documents_type_status CHECK (
        (doc_type = 'regulation' AND status = 'in_force')
        OR (doc_type = 'guidance' AND status IN ('final', 'draft'))
    )
);

-- One row per chunk (data/chunks.jsonl), independent of any model.
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id      text PRIMARY KEY,
    doc_id        text NOT NULL REFERENCES documents (doc_id),
    section_id    text NOT NULL,
    location      text NOT NULL,
    title         text,
    subpart       text,
    chunk_index   integer NOT NULL CHECK (chunk_index >= 1),
    chunk_count   integer NOT NULL CHECK (chunk_count >= chunk_index),
    page_start    integer,
    page_end      integer,
    source_sha256 text NOT NULL,
    text          text NOT NULL,
    embed_text    text NOT NULL,
    char_count    integer NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc_id_idx ON chunks (doc_id);

-- One row per embedding model, pinned to a Hugging Face commit.
CREATE TABLE IF NOT EXISTS embedding_models (
    model_name     text PRIMARY KEY,
    model_revision text NOT NULL,   -- Hugging Face commit hash
    dims           integer NOT NULL CHECK (dims > 0),
    query_prefix   text NOT NULL DEFAULT '',
    max_tokens     integer,
    UNIQUE (model_name, dims)
);

-- One row per (chunk, model). The column has no fixed size so models of
-- different sizes share the table; the CHECK and the composite foreign key
-- tie each vector's size to its model. A future HNSW index would be a
-- partial expression index per model, e.g.
--   CREATE INDEX ON embeddings USING hnsw ((embedding::vector(768)) vector_cosine_ops)
--   WHERE model_name = 'BAAI/bge-base-en-v1.5';
CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id       text NOT NULL REFERENCES chunks (chunk_id) ON DELETE CASCADE,
    model_name     text NOT NULL,
    model_revision text NOT NULL,
    dims           integer NOT NULL,
    embedding      vector NOT NULL,
    embedded_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, model_name),
    FOREIGN KEY (model_name, dims) REFERENCES embedding_models (model_name, dims),
    CHECK (vector_dims(embedding) = dims)
);
