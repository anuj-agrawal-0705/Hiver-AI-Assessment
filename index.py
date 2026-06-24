#!/usr/bin/env python3
"""
Build a BM25 retrieval index over knowledge_base.jsonl — pure standard library.

Why BM25 (not embeddings): zero dependencies, instant build, deterministic, and
strong for support tickets where the query shares vocabulary with the ticket
(feature names, error strings, settings). To upgrade to semantic search later,
swap the retriever in ask.py for an embedding model — the index format here is
self-contained and easy to replace.

Run:  python3 index.py
Out:  rag_index.pkl
"""
import json, re, math, pickle, sys
from collections import Counter

SRC = "knowledge_base.jsonl"
OUT = "rag_index.pkl"
SUBJECT_BOOST = 3   # repeat subject tokens N times so title terms weigh more

STOPWORDS = set("""
a an the and or but if then else of to in on at by for with from as is are was were
be been being this that these those it its i you we they he she him her our your their
have has had do does did will would can could should may might must not no yes hi hello
please thanks thank regards hey re fwd would like need want get got our us am pm
""".split())

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\.\-_/$]*")

def tokenize(text):
    toks = TOKEN_RE.findall(text.lower())
    out = []
    for t in toks:
        t = t.strip("._-/")
        if len(t) < 2 or t in STOPWORDS:
            continue
        out.append(t)
    return out

def main():
    docs = []
    with open(SRC) as f:
        for line in f:
            line = line.strip()
            if line:
                docs.append(json.loads(line))
    if not docs:
        sys.exit("No documents found in " + SRC)

    doc_tokens = []
    df = Counter()           # document frequency per term
    for d in docs:
        # subject boosted by repetition; body = full transcript
        text = (d.get("title", "") + " ") * SUBJECT_BOOST + d.get("content", "")
        toks = tokenize(text)
        doc_tokens.append(toks)
        for term in set(toks):
            df[term] += 1

    N = len(docs)
    avgdl = sum(len(t) for t in doc_tokens) / N
    idf = {term: math.log(1 + (N - n + 0.5) / (n + 0.5)) for term, n in df.items()}

    postings = []  # per-doc: {term: tf}, and length
    for toks in doc_tokens:
        postings.append({"tf": dict(Counter(toks)), "len": len(toks)})

    index = {
        "docs": [{k: d.get(k) for k in ("id", "title", "domain", "categories", "content")} for d in docs],
        "postings": postings,
        "idf": idf,
        "avgdl": avgdl,
        "N": N,
        "k1": 1.5,
        # b=0.4 (not the usual 0.75): support threads vary wildly in length (2–29
        # messages) and length is noise here, so we soften length-normalization to
        # stop long, substantive tickets from being out-ranked by short ones.
        "b": 0.4,
    }
    with open(OUT, "wb") as f:
        pickle.dump(index, f)
    print(f"Indexed {N} threads | vocab {len(idf)} terms | avg doc length {avgdl:.0f} tokens")
    print(f"Wrote {OUT}")

if __name__ == "__main__":
    main()
