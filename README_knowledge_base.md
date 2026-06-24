# Hiver Support — Cleaned Knowledge Base

Built from `conversations.json` (251 threads, 1,093 messages of Hiver customer support email).

## What was cleaned
Each raw message body was ~7,100 chars of mostly noise. Removed:
- Quoted reply history (`>` chains, "On … wrote:", Portuguese "Em … escreveu:", Outlook `From:/Sent:` headers, forwarded blocks)
- Hiver feedback-survey blocks ("How satisfied are you with our service? Not satisfied / Okay / Satisfied") and their tracking URLs
- Email signatures (sign-off + advisor footer), with the agent name extracted into its own field
- `\xa0`, `\r\n`, zero-width chars, HTML entities, collapsed whitespace
- `Re:/Fwd:` prefixes normalized out of subjects

Result: **avg message 7,115 → 419 chars (94% noise removed)**, 3 empty messages dropped.

## Files
| File | Format | Use |
|------|--------|-----|
| `conversations_clean.json` | nested JSON | full cleaned threads + metadata (categories, domain, dates, per-message agent_name) |
| `knowledge_base.jsonl` | JSONL, one thread per line | drop-in for embedding / RAG ingestion (`id`, `title`, `domain`, `categories`, `content`) |
| `knowledge_base_summary.csv` | CSV | human/spreadsheet review: subject, category, customer's first message, agent's resolution |
| `clean.py` | script | reproducible pipeline — re-run when new exports arrive |

## Schema (`conversations_clean.json`)
```
threadId, subject, subject_raw, customer_email, customer_domain,
categories[], num_messages, first_date, last_date,
messages[]: { seq, role(customer|agent), from, to, date, agent_name, text }
```

## Categories (rule-based, top-2 per thread)
Bug/Issue, Shared Inbox & Email, Reports & Analytics, Billing & Renewal,
Permissions & Users, Integrations, Trial & Account, Automation & Rules,
Custom Domain & Setup, Import & Migration, Mobile App, Training & Demo.

## Known data-quality notes
- `customer` was empty on 78 threads; back-filled from the first customer-role `from` address where possible (173/251 resolved).
- Top domains are skewed by `google.com` / `googlemail.com` (customers on Gmail) and `grexit.com` / `hiverhq.*` (Hiver's own/internal addresses) — exclude internal domains before doing per-customer analytics.
- Categories are keyword-based (fast, deterministic, but approximate). For higher precision, re-tag with an LLM pass.

---

# RAG Question-Answering

Ask natural-language questions and get answers grounded in real past tickets.

## Files
| File | Role |
|------|------|
| `system_prompt.md` | **Edit this** — all guidelines & guardrails the assistant follows (grounding, citations, PII/safety, escalation, tone). Loaded fresh on every question. |
| `index.py` | Builds the BM25 retrieval index from `knowledge_base.jsonl` → `rag_index.pkl` |
| `ask.py` | Retrieves top tickets → assembles the grounded prompt → answers via Claude |
| `rag_index.pkl` | The built index (regenerate whenever the knowledge base changes) |

## Setup & use
```bash
python3 index.py                              # build once (re-run after new data)
export ANTHROPIC_API_KEY=sk-ant-...           # enables live answers (optional)
python3 ask.py "how do I verify a custom domain?"
python3 ask.py --show -k 8 "netsuite integration"   # show retrieved tickets, fetch 8
```
- **No API key?** `ask.py` prints the fully-assembled, guard-railed prompt — paste it into Claude.ai. The retrieval still runs locally.
- **No dependencies** — pure Python stdlib (works on Python 3.14). Retrieval is BM25; the Claude call uses `urllib`, not the SDK.

## How the guardrails hold
1. **Relevance floor** — if the best ticket scores below `--min-score` (default 4.0), the query is refused with "needs a human agent" *before* any model call.
2. **Grounded prompt** — only the retrieved tickets are passed as context; `system_prompt.md` forbids outside knowledge and requires citing the `[threadId]` used.
3. Result: answers are *authentic* (quote real agent resolutions) and *accurate* (no fabrication; explicit "not found" when there's no precedent).

## Upgrading to semantic retrieval (later)
BM25 is lexical. When you want paraphrase-robust matching, swap `bm25_search` in
`ask.py` for an embedding model (e.g. Voyage AI — Anthropic's recommended embeddings —
or a local sentence-transformer once Python 3.14 wheels are available). The index
format and the rest of the pipeline stay the same.
