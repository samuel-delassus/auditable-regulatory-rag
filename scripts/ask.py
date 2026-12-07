"""Answer a question from the corpus with cited sources (retrieve + Claude).

Usage:
    python scripts/ask.py "question" [--k 5]

Every call is logged to logs/llm_calls.jsonl.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).parent))
from search import retrieve  # noqa: E402

PROMPT_FILE = Path("prompts/answer_v1.md")
LOG_FILE = Path("logs/llm_calls.jsonl")

# Pinned generation settings. No temperature: removed from the API
# (version 2026-10-21); thinking cannot be disabled on Opus 5.5.
MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 8000

# USD per million tokens, from https://platform.claude.com/docs/en/about-claude/pricing
# (checked 2026-11-30). Thinking tokens are billed as output.
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00,
                        "cache_write": 5.00, "cache_read": 0.20},
}

IDK = "I don't know: the provided sources do not answer this question."
CITATION = re.compile(r"\[(\d+(?:\s*[-–,]\s*\d+)*)\]")


def format_excerpt(n: int, h: dict) -> str:
    header = " | ".join([
        f"[{n}] {h['location']}",
        h["doc_title"],
        f"{h['doc_type']}, {h['status']}",
        f"issued {h['issue_date'] or 'unknown'}",
    ])
    return f"{header}\n{h['text']}"


def build_prompt(template: str, question: str, hits: list[dict]) -> str:
    excerpts = "\n\n".join(format_excerpt(n, h) for n, h in enumerate(hits, 1))
    # Plain replacement, not str.format: excerpt text may contain braces.
    return template.replace("{excerpts}", excerpts).replace("{question}", question)


def cited_numbers(answer: str) -> set[int]:
    """All excerpt numbers cited as [n], [n, m] or [n-m]."""
    nums = set()
    for group in CITATION.findall(answer):
        for part in re.split(r"\s*,\s*", group):
            bounds = [int(x) for x in re.split(r"\s*[-–]\s*", part)]
            nums.update(range(bounds[0], bounds[-1] + 1))
    return nums


def check_citations(answer: str, n_excerpts: int) -> list[str]:
    warnings = []
    cited = cited_numbers(answer)
    bad = sorted(n for n in cited if not 1 <= n <= n_excerpts)
    if bad:
        warnings.append(f"cites excerpts that were not provided: {bad} (provided 1-{n_excerpts})")
    if not cited and answer.strip() != IDK:
        warnings.append("answer cites no excerpt and is not the exact \"I don't know\" reply")
    if IDK in answer and cited:
        warnings.append("\"I don't know\" reply with citations")
    return warnings


def estimate_cost(model: str, usage) -> float | None:
    p = PRICES.get(model)
    if p is None:
        return None
    cache_write = getattr(usage, "cache_creation_input_tokens", None) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", None) or 0
    return round((usage.input_tokens * p["input"] + usage.output_tokens * p["output"]
                  + cache_write * p["cache_write"] + cache_read * p["cache_read"]) / 1e6, 6)


def page_range(h: dict) -> str:
    if h["page_start"] is None:
        return "-"
    if h["page_end"] in (None, h["page_start"]):
        return f"p. {h['page_start']}"
    return f"pp. {h['page_start']}-{h['page_end']}"


def write_log(entry: dict) -> None:
    LOG_FILE.parent.mkdir(exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()

    load_dotenv()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ERROR ANTHROPIC_API_KEY missing in .env (see .env.example)")

    template = PROMPT_FILE.read_text(encoding="utf-8")
    r = retrieve(args.question, k=args.k)
    hits = r["hits"]
    prompt = build_prompt(template, args.question, hits)

    log = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "question": args.question,
        "prompt_file": str(PROMPT_FILE),
        "prompt_version": PROMPT_FILE.stem,
        "prompt_template_sha256": hashlib.sha256(template.encode()).hexdigest(),
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "model": MODEL,
        "effort": EFFORT,
        "max_tokens": MAX_TOKENS,
        "retrieval": {"model": r["model"], "revision": r["revision"],
                      "prefix_used": r["prefix_used"], "k": args.k},
        "chunks": [{"n": n, "chunk_id": h["chunk_id"], "score": round(h["score"], 4)}
                   for n, h in enumerate(hits, 1)],
    }

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
    t0 = time.monotonic()
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            output_config={"effort": EFFORT},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as e:
        log.update(latency_s=round(time.monotonic() - t0, 2),
                   error=f"{type(e).__name__}: {getattr(e, 'message', str(e))}",
                   request_id=getattr(e, "request_id", None))
        write_log(log)
        raise SystemExit(f"ERROR API call failed: {log['error']}")
    latency = round(time.monotonic() - t0, 2)

    answer = "".join(b.text for b in response.content if b.type == "text").strip()
    warnings = check_citations(answer, len(hits)) if answer else []
    errors = []
    if response.model != MODEL:
        errors.append(f"answered by {response.model}, not {MODEL}")
    if response.stop_reason == "refusal":
        details = response.stop_details
        errors.append(f"refusal (category: {getattr(details, 'category', None)}, "
                      f"explanation: {getattr(details, 'explanation', None)})")
    elif response.stop_reason != "end_turn":
        errors.append(f"stopped early: stop_reason={response.stop_reason}")

    log.update(
        model_served=response.model,
        request_id=response._request_id,
        stop_reason=response.stop_reason,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        cost_usd=estimate_cost(MODEL, response.usage),
        latency_s=latency,
        answer=answer,
        citation_warnings=warnings,
        errors=errors,
    )
    write_log(log)

    print(f"Q: {args.question}\n")
    print(answer or "(no answer text)")
    cited = cited_numbers(answer)
    print("\nSources (* = cited):")
    for n, h in enumerate(hits, 1):
        mark = "*" if n in cited else " "
        pages = page_range(h)
        # PDF locations already end with the pages ("Section III.A, pp. 6-7").
        location = h["location"] if pages == "-" else h["location"].removesuffix(f", {pages}")
        print(f"{mark}[{n}] -> {location}, {h['doc_title']}, {pages} "
              f"[{h['doc_type']}/{h['status']}] (score {h['score']:.3f})")
    print(f"\n{MODEL} effort={EFFORT} | {response.usage.input_tokens} in / "
          f"{response.usage.output_tokens} out tokens | ~${log['cost_usd']:.4f} | "
          f"{latency}s | {response._request_id}")
    for w in warnings:
        print(f"WARNING citation: {w}")
    for e in errors:
        print(f"ERROR {e}")
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
