"""Split extracted sections into chunks for embedding.

Usage:
    python scripts/chunk.py [--max-chars 1500] [--overlap 1]
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

SECTIONS_DIR = Path("data/sections")
OUT = Path("data/chunks.jsonl")


def joined_size(parts: list[str]) -> int:
    """Length of the parts once joined with newlines."""
    return sum(len(p) for p in parts) + max(len(parts) - 1, 0)


def split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """Split a paragraph longer than max_chars at sentence ends."""
    sentences = re.split(r"(?<=\.) ", paragraph)
    pieces, current = [], ""
    for s in sentences:
        if len(s) > max_chars:
            # A single sentence longer than the limit: cut it into fixed slices.
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(s[i:i + max_chars] for i in range(0, len(s), max_chars))
            continue
        candidate = f"{current} {s}" if current else s
        if len(candidate) > max_chars:
            pieces.append(current)
            current = s
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def chunk_section(section: dict, max_chars: int, overlap: int) -> list[str]:
    """Return the chunk texts of one section."""
    text = section["text"]
    if len(text) <= max_chars:
        return [text]

    # Paragraphs, with over-long ones split into sentences
    paragraphs = []
    for p in text.split("\n"):
        if len(p) > max_chars:
            print(f"WARNING {section['doc_id']} {section['section_id']}: "
                  f"paragraph of {len(p)} chars split at sentences")
            paragraphs.extend(split_long_paragraph(p, max_chars))
        else:
            paragraphs.append(p)

    chunks = []
    current = []  # paragraphs of the chunk being built
    for p in paragraphs:
        if current and joined_size(current + [p]) > max_chars:
            chunks.append("\n".join(current))
            kept = current[-overlap:] if overlap else []
            # Drop the overlap if it leaves no room for the next paragraph
            if joined_size(kept + [p]) > max_chars:
                kept = []
            current = list(kept)
        current.append(p)
    if current:
        chunks.append("\n".join(current))

    # No paragraph may be lost
    for p in paragraphs:
        if not any(p in c for c in chunks):
            print(f"ERROR {section['doc_id']} {section['section_id']}: "
                  f"paragraph lost: {p[:60]!r}")
    return chunks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-chars", type=int, default=1500)
    parser.add_argument("--overlap", type=int, default=1, help="paragraphs repeated")
    args = parser.parse_args()

    all_chunks = []
    n_sections = 0
    n_split = 0
    for path in sorted(SECTIONS_DIR.glob("*.jsonl")):
        for line in path.open(encoding="utf-8"):
            section = json.loads(line)
            n_sections += 1
            texts = chunk_section(section, args.max_chars, args.overlap)
            if len(texts) > 1:
                n_split += 1
            header_lines = [x for x in (section["title"], section["subpart"]) if x]
            header = "\n".join(header_lines) + "\n\n"
            for i, chunk_text in enumerate(texts, start=1):
                embed_text = header + chunk_text
                all_chunks.append({
                    "chunk_id": f"{section['doc_id']}#{section['section_id']}#{i}",
                    "doc_id": section["doc_id"],
                    "section_id": section["section_id"],
                    "location": section["location"],
                    "title": section["title"],
                    "subpart": section["subpart"],
                    "chunk_index": i,
                    "chunk_count": len(texts),
                    "page_start": section["page_start"],
                    "page_end": section["page_end"],
                    "source_sha256": section["source_sha256"],
                    "text": chunk_text,
                    "embed_text": embed_text,
                    "char_count": len(embed_text),
                })

    # Unique chunk IDs
    duplicates = [cid for cid, n in Counter(c["chunk_id"] for c in all_chunks).items() if n > 1]
    if duplicates:
        raise SystemExit(f"ERROR duplicate chunk_id: {duplicates[:5]}")

    with OUT.open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    sizes = [c["char_count"] for c in all_chunks]
    print(f"{n_sections} sections -> {len(all_chunks)} chunks "
          f"({n_split} sections split), max_chars={args.max_chars}, overlap={args.overlap}")
    print(f"embed_text size: min {min(sizes)}, avg {sum(sizes) // len(sizes)}, max {max(sizes)}")
    print(f"Written to {OUT}")


if __name__ == "__main__":
    main()