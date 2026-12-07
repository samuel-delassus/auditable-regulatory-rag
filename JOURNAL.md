# Project journal

Short log of decisions, problems and lessons learned.
One entry per work session.

## 2026-11-05 to 2026-11-07 — Corpus definition and download

**Done**
- Defined a corpus of 11 FDA documents (2 regulations, 8 final guidances, 1 draft) in `data/corpus.csv`.
- Wrote `scripts/download_corpus.py` with Claude Code; 11 files downloaded, SHA-256 hashes recorded in `data/manifest.csv`.

**Decisions**
- Source PDFs are not versioned: the corpus is rebuilt from `corpus.csv` and verified with hashes (reproducible, lightweight repo).
- Mixed regulations (binding) and guidances (non-binding) so answers can state which kind of source they rely on.
- Dates: the date printed on the document wins over the web page (e.g. Part 11 guidance: PDF says August 2003, web page says September 2003).
  Partial dates (YYYY-MM) are allowed rather than inventing a day.
- Removed the `issuer` column: costly to fill, error-prone, and no feature uses it. Rule: no metadata without a feature that needs it.
- eCFR regulations fetched through the eCFR API (XML, pinned to 2026-10-23) instead of the HTML pages: structured sections and a frozen version.

**Problems**
- The eCFR HTML pages returned HTTP 200 but redirected to a bot-block page.
  A status-code check would have accepted it; the content check (section marker "11.10") caught it.

**Working with AI assistants**
- Good: proposed a plan before coding, flagged the eCFR risk itself, tested in a scratch folder without touching my data.
- I had to specify: recompute hashes from the files on disk (not from the old manifest), never spoof a browser User-Agent on a 403, add a content check for HTML/XML.

**Next**
- Write `scripts/extract.py` myself, starting with the Part 11 XML.
- Verify manually the questions drafted with Claude in `eval/reference_part11.csv`.


## 2026-11-22 — Sections extraction (eCFR regulations)

**Done**
- Explored the eCFR XML structure: DIV5 = part, DIV6 = subpart, DIV8 = section; text in P, amendment history in CITA.
- Wrote `scripts/extract.py` step by step with guidance from Claude (chat): one JSONL file per regulation in `data/sections/`, one line per section.
- Result: Part 11 = 10 sections; Part 820 = 6 sections (3 reserved sections skipped).

**Decisions**
- Raw files and extracted sections are not versioned: they are rebuilt from corpus.csv (download) and the scripts (extraction).
- No change history inside the download script: manifest.csv is versioned, so `git log -p data/manifest.csv` shows what changed between downloads.
  Rule: commit the manifest after each download that changes it.
- Each section stores the SHA-256 of its source file, so any answer can be traced back to the exact document version. Extraction refuses a document that is missing from the manifest.
- CITA (amendment history) is kept in a separate `citation` field, not in the text, to avoid polluting retrieval.
- Reserved sections ("[Reserved]", no text) are skipped.
- The extraction handles the structures found in the current corpus only; any unknown tag triggers a warning instead of being silently dropped.
- Only one version per document; keeping older versions is for v2.

**Problems**
- Part 820 contains a table (nested in DIV elements). Extracting only P elements would have silently dropped it. Tables are converted to text: caption, then one line per row ("cell | cell").
- § 820.10(e) mentions regulatory consequences of non-compliance: question q032 ("What fines...") is not fully unanswerable; to review.

**Working with AI assistants**
- Claude (chat) helped with the script skeleton, design suggestions and Python syntax; I wrote, debugged and verified the code.

**Next**
- Extract the 9 PDF guidance documents into the same JSONL format.
- Verify the reference questions in `eval/reference_part11.csv`.


## 2026-11-23 to 2026-11-25 — PDF extraction and checks

**Done**
- Extracted the 9 PDF guidance documents into the same JSONL format as
  the regulations (`scripts/extract_pdf.py`): 310 sections in total
  for the 11 documents, with page numbers.
- Manual spot checks: PCCP section III (footnotes, page break) and CSA
  Table 1 (section V.A(6), pp. 20-24).
- Added `scripts/check_extraction.py`: checks all 11 documents (schema,
  unique section IDs, no empty section, source hash, text coverage).
- Added `scripts/show_sections.py` to inspect the output.
- Renamed `extract.py` to `extract_cfr.py`.

**Decisions**
- pdfplumber (MIT license) rather than PyMuPDF (AGPL).
- Page numbers = physical PDF pages, as shown in a PDF viewer.
- Footnotes kept at the end of the section that cites them.
- Long sections kept whole: splitting belongs to the chunking step.
- Duplicate section numbers in a PDF get a unique ID (e.g. GPSV 2.4(2)).
- Line-end hyphens: join without a space ("AI-DSF"), except suspended
  hyphens ("pre- and post-market"). In-line spaces kept as printed.
- The checker excludes repeated table header rows; the count is reported
  and matches the extractor's own count.

**Problems**
- The coverage check proves no text is lost, not that it is well placed
  or clean: manual spot checks are still needed.
- Manual checks found two general defects the checker cannot see:
  table headers repeated on each page, and a space after line-end
  hyphens ("AI- DSF"). Both fixed in the extraction (16 repeated
  header rows dropped, 43 hyphen joins).

**Working with AI assistants**
- Claude Code wrote the PDF extraction and the checker from my spec and
  tested the checker on deliberately corrupted data; I reviewed the plan,
  made the design choices and spot-checked the output.

**Next**
- Chunking, embeddings and storage in PostgreSQL + pgvector.
- Evaluation idea: the PCCP guidance (2024) says the QMSR "will take
  effect" in 2026, now outdated: test that answers rely on the regulation.


## 2026-11-29 — Chunking

**Done**
- `scripts/chunk.py`: 310 sections -> 1002 chunks (187 sections split),
  max_chars=1500, overlap=1 paragraph. No paragraph lost.

**Decisions**
- Split at paragraph boundaries; over-long paragraphs split at sentences.
- One paragraph of overlap between chunks of the same section.
- Each chunk has `text` (for citations) and `embed_text` (title and
  heading path + text, for retrieval).
- Page numbers are the section's, not the chunk's (known limitation).

**Working with AI assistants**
- Chunking script provided by Claude (chat); I reviewed and ran it.

## 2026-11-29 to 2026-11-30 — Database, embeddings and search

**Done**
- PostgreSQL + pgvector in Docker Compose (image pinned by digest,
  named volume, localhost only, credentials in `.env`).
- Schema in `db/schema.sql`: `documents`, `chunks`, `embedding_models`,
  `embeddings`.
- `scripts/embed.py`: 1002 chunks embedded with BAAI/bge-base-en-v1.5
  (MIT, 768 dims, 512 tokens) on the GPU in about 20-30 s, loaded in
  one transaction.
- `scripts/search.py`: exact cosine search, top k with score, location
  and doc_type/status.

**Decisions**
- Embeddings in a separate table keyed by (chunk_id, model), vector
  size per model, so several models can be compared later.
- Model pinned to its Hugging Face commit, stored with each embedding.
- Query prefix from the model card on by default; `--no-prefix` kept
  for comparison.
- Rerun = upsert on primary keys + deletion of chunks no longer in
  `chunks.jsonl`, in the same transaction.
- `issue_date` stored as text (partial dates allowed); doc_type/status
  constrained to binding (regulation) vs. non-binding (guidance, draft).
- No vector index: exact search is fast enough for ~1000 chunks.

**Problems**
- One chunk is over 512 tokens and gets truncated
  (`guid-ai-lifecycle-draft#Appendix F#11`, a table, 573 tokens).
  Kept for the chunk-size experiments (token-based limit).
- "Are surgeon's gloves subject to design controls?" fails: the answer
  (§820.10(c), table 1) ranks 44 (28 without prefix). Partly vocabulary
  mismatch: the QMSR says "Design and Development, Clause 7.3", not
  "design controls" (older QSR wording). Kept as a test case.

**Working with AI assistants**
- Claude Code built the database, embedding and search scripts from my
  spec; I reviewed the plan and the results.

**Next**
- Hybrid search (keyword + vector) and reranking, tested on the gloves
  question.
- Chunk-size experiments with a token-based limit.
- Compare embedding models (Octen/Octen-Embedding-0.6B, 1024 dims).


## 2026-11-30 — Answer generation and footnote markers

**Done**
- `scripts/ask.py`: retrieves the top 5 chunks, fills `prompts/answer_v1.md`,
  calls Claude and prints a cited answer with a source list.
- Each call logged to `logs/llm_calls.jsonl` (not versioned): prompt
  version and hashes, model, chunk_ids with scores, tokens, cost,
  latency, request ID, answer, warnings.
- Citation check: every [n] in the answer must refer to a provided
  excerpt.
- Tested on 4 questions (~$0.09): Part 11 and assurance record answered
  with citations; gloves and EU MDR -> "I don't know".
- Footnote markers renamed at extraction: [27] -> [fn27], in the text and
  in the footnote list. Extraction, checker (11/11 OK), chunking
  (1004 chunks) and embeddings rerun.

**Decisions**
- Claude Opus 5.5 (`claude-opus-5-5`, $4/$20 per MTok), effort medium,
  max_tokens 8000, all pinned. Cost about $0.01-0.03 per question.
- No temperature: removed from the API (version 2026-10-21).
  Reproducibility comes from pinning and logging, not sampling.
- No refusal fallback: a refusal, a truncated answer or an answer from
  another model fails visibly and is logged.
- `search.py` exposes `retrieve()`, reused by `ask.py`.

**Problems**
- Citation check flagged "[27]" on the assurance question: a footnote
  marker from the source, not a hallucination. 444 of 1002 chunks had
  [n] footnote markers that collided with excerpt numbers. Fixed by the
  [fnN] renaming; the warning is gone.
- After the renaming, all 310 sections are identical except for the
  marks. The extra characters shifted chunk boundaries in 31 chunks and
  added 2 chunks. Search top 5 unchanged for the 3 test questions (only
  near-tied chunks swapped).
- The gloves question still fails at retrieval (answer chunk now rank
  45); the model correctly says "I don't know".

**Working with AI assistants**
- Claude Code built `ask.py` from my spec and found the footnote
  collision through the citation check; I chose the fix (rename at
  extraction) and reviewed the plan and the results.

**Next**
- Evaluation set with expected sources, run with `ask.py`.
- Hybrid search and reranking (gloves question).
- Chunk-size experiments with a token-based limit.
