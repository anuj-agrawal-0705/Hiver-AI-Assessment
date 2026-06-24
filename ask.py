#!/usr/bin/env python3
"""
Ask a question against the Hiver support knowledge base (RAG).

  python3 ask.py "how do I verify a custom domain?"
  python3 ask.py -k 8 "netsuite integration"      # retrieve 8 tickets
  python3 ask.py --show "tiered plan pricing"      # also print retrieved tickets

Flow: BM25 retrieve top-k tickets -> build a grounded prompt from system_prompt.md
-> if ANTHROPIC_API_KEY is set, call Claude (via stdlib urllib, no SDK needed) and
print a grounded, cited answer. Otherwise print the assembled prompt to paste into
Claude. All guardrails live in system_prompt.md — edit that file, not this one.
"""
import json, os, sys, pickle, argparse, urllib.request, shutil, subprocess
from index import tokenize  # reuse the exact same tokenizer

INDEX = "rag_index.pkl"
GUIDELINES = "system_prompt.md"
PROMPT_OUT = "last_query.txt"
MODEL = "claude-opus-4-8"
API_URL = "https://api.anthropic.com/v1/messages"
# Common install locations for the standalone Claude Code CLI (subscription auth).
CLI_CANDIDATES = ["claude",
                  os.path.expanduser("~/.claude/local/claude"),
                  os.path.expanduser("~/.local/bin/claude"),
                  "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]

def load_index():
    if not os.path.exists(INDEX):
        sys.exit(f"{INDEX} not found — run `python3 index.py` first.")
    with open(INDEX, "rb") as f:
        return pickle.load(f)

def bm25_search(index, query, k):
    q_terms = [t for t in tokenize(query) if t in index["idf"]]
    k1, b, avgdl = index["k1"], index["b"], index["avgdl"]
    scored = []
    for i, post in enumerate(index["postings"]):
        tf, dl = post["tf"], post["len"]
        s = 0.0
        for term in q_terms:
            if term in tf:
                f = tf[term]
                s += index["idf"][term] * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / avgdl))
        if s > 0:
            scored.append((s, i))
    scored.sort(reverse=True)
    return [(index["docs"][i], s) for s, i in scored[:k]]

def build_context(hits):
    blocks = []
    for d, score in hits:
        cats = ", ".join(d.get("categories") or [])
        blocks.append(
            f"[{d['id']}] subject: {d['title']}\n"
            f"categories: {cats}\n"
            f"--- transcript ---\n{d['content']}"
        )
    return "\n\n========================================\n\n".join(blocks)

def call_claude(system, user, api_key):
    body = json.dumps({
        "model": MODEL,
        "max_tokens": 1024,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }).encode()
    req = urllib.request.Request(
        API_URL, data=body, method="POST",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read())
    return "".join(p.get("text", "") for p in data.get("content", []))

def find_cli():
    for c in CLI_CANDIDATES:
        path = shutil.which(c) if os.path.basename(c) == c else (c if os.path.exists(c) else None)
        if path:
            return path
    return None

def call_claude_cli(cli, system, user):
    """Run the standalone Claude Code CLI in headless mode (uses subscription auth)."""
    out = subprocess.run(
        [cli, "-p", "--model", MODEL, "--append-system-prompt", system],
        input=user, capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "claude CLI failed")
    return out.stdout.strip()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="+")
    ap.add_argument("-k", type=int, default=8, help="tickets to retrieve (default 8)")
    ap.add_argument("--min-score", type=float, default=4.0,
                    help="drop the query if the top ticket scores below this (default 4.0)")
    ap.add_argument("--backend", choices=["auto", "api", "cli", "file"], default="auto",
                    help="LLM backend: auto-detect (default), api key, local Claude CLI, or write prompt to file")
    ap.add_argument("--show", action="store_true", help="also print retrieved tickets")
    args = ap.parse_args()
    question = " ".join(args.question)

    index = load_index()
    hits = bm25_search(index, question, args.k)

    if not hits or hits[0][1] < args.min_score:
        print("I'm not able to confirm this for your account from here — "
              "let me connect you with a Hiver support specialist who can help.")
        return

    if args.show:
        print("\n=== RETRIEVED TICKETS ===")
        for d, s in hits:
            print(f"  {s:6.2f}  [{d['id']}] {d['title']}")
        print()

    system = open(GUIDELINES).read()
    context = build_context(hits)
    user = f"CONTEXT (retrieved past tickets):\n\n{context}\n\n========\n\nQUESTION: {question}"

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    cli = None if args.backend == "api" else find_cli()

    # Backend priority: explicit flag, else API key, else local CLI, else file.
    if args.backend == "api" or (args.backend == "auto" and api_key):
        if not api_key:
            sys.exit("ANTHROPIC_API_KEY not set.")
        try:
            print(call_claude(system, user, api_key)); return
        except Exception as e:
            print(f"[API call failed: {e}] — falling back to file.\n")
    elif (args.backend == "cli" or args.backend == "auto") and cli:
        try:
            print(f"(answering locally via Claude Code CLI: {cli} — no API key needed)\n")
            print(call_claude_cli(cli, system, user)); return
        except Exception as e:
            print(f"[CLI call failed: {e}] — falling back to file.\n")

    # File fallback: write the grounded prompt for your Claude session to answer.
    with open(PROMPT_OUT, "w") as f:
        f.write("=== SYSTEM ===\n" + system + "\n\n=== USER ===\n" + user)
    print(f"No local model backend available. Wrote the grounded prompt to {PROMPT_OUT}.\n"
          f"Answer it without leaving Claude: tell your Claude session\n"
          f'  "Answer {PROMPT_OUT} following the SYSTEM guidelines exactly."\n'
          f"Or install the CLI for one-command answers:  npm i -g @anthropic-ai/claude-code && claude login")

if __name__ == "__main__":
    main()
