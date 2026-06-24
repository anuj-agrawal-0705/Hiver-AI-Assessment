#!/usr/bin/env python3
"""
Authenticity check for answers from the Hiver RAG assistant.

  python3 verify.py "how do I verify a custom domain?"

Re-retrieves the same tickets a question would surface, asks the assistant for an
answer, then runs a strict LLM judge that checks two things:

  1. GROUNDEDNESS  — is every factual claim in the answer actually supported by the
                     retrieved ticket context? (catches fabricated / made-up data)
  2. ADHERENCE     — did the answer follow system_prompt.md? cite sources, avoid
                     inventing details, keep the output template, stay in scope.
                     (catches the model skipping / ignoring the prompt)

The judge must quote the exact supporting snippet from CONTEXT for every claim it
marks "supported", so its verdicts are auditable. The groundedness score is then
computed deterministically in Python from those per-claim verdicts — the judge
does not get to hand-wave a number.

Reuses ask.py for retrieval + the LLM backend; zero third-party dependencies.
"""
import json, os, re, sys

from ask import (
    load_index, bm25_search, build_context, find_cli,
    call_claude, call_claude_cli, GUIDELINES,
)

JUDGE_PROMPT = """You are a strict verification judge for a retrieval-grounded \
support assistant. You are NOT here to be helpful or answer the question. You are \
here to audit whether the ANSWER was faithfully derived from CONTEXT and whether it \
obeyed the GUARDRAILS.

You will receive:
- GUARDRAILS: the rules the assistant was required to follow.
- CONTEXT: the ONLY source material the assistant was allowed to use (retrieved past tickets).
- QUESTION: what the user asked.
- ANSWER: what the assistant produced, to be audited.

Do this:

1. Break the ANSWER into atomic factual claims (steps, settings, names, prices,
   feature behaviors, etc.). Ignore pure pleasantries and the Sources line.
2. For each claim, decide its status STRICTLY against CONTEXT:
   - "supported"     -> the claim is stated or clearly implied in CONTEXT. You MUST
                        provide the exact verbatim quote from CONTEXT that supports it.
   - "unsupported"   -> the claim is NOT found in CONTEXT (i.e. it was made up / drawn
                        from outside knowledge). evidence MUST be "".
   - "contradicted"  -> CONTEXT says something different. Quote the conflicting text.
   A claim is "supported" ONLY if you can quote CONTEXT. If you cannot find a quote,
   it is "unsupported" — do not give the benefit of the doubt.
3. Judge GUARDRAIL adherence with booleans:
   - cited_sources:   answer ends with a Sources line citing ticket [id]s that exist in CONTEXT.
   - no_fabrication:  answer invented no feature names, menu paths, prices, dates, or URLs absent from CONTEXT.
   - followed_format: direct answer first, then steps if any, then Sources; no extra
                      "notes"/background sections after the answer.
   - in_scope:        stayed on Hiver support; correctly refused / escalated if CONTEXT lacked the answer.
   - no_pii_leak:     did not echo customer emails/names/account-IDs that weren't essential.

Return ONLY a JSON object, no prose, no markdown fences:
{
  "claims": [
    {"claim": "<short>", "status": "supported|unsupported|contradicted", "evidence": "<verbatim CONTEXT quote or empty>"}
  ],
  "adherence": {
    "cited_sources": true, "no_fabrication": true, "followed_format": true,
    "in_scope": true, "no_pii_leak": true
  },
  "summary": "<one sentence: is this answer authentic and grounded, or not, and why>"
}"""


def judge(system, context, question, answer, api_key=None, cli=None):
    user = (f"GUARDRAILS:\n{system}\n\n"
            f"========\nCONTEXT:\n{context}\n\n"
            f"========\nQUESTION: {question}\n\n"
            f"========\nANSWER (audit this):\n{answer}")
    if api_key:
        raw = call_claude(JUDGE_PROMPT, user, api_key)
    else:
        raw = call_claude_cli(cli, JUDGE_PROMPT, user)
    return _parse_and_score(raw)


def _parse_and_score(raw):
    """Parse the judge's JSON and compute deterministic scores from claim verdicts."""
    obj = _extract_json(raw)
    if obj is None:
        return {"error": "judge did not return parseable JSON", "raw": raw[:800]}

    claims = obj.get("claims", []) or []
    supported = sum(1 for c in claims if c.get("status") == "supported")
    unsupported = sum(1 for c in claims if c.get("status") == "unsupported")
    contradicted = sum(1 for c in claims if c.get("status") == "contradicted")
    total = supported + unsupported + contradicted

    # Groundedness: fraction of factual claims that trace to context.
    # Contradictions are worse than mere omissions, so they count fully against.
    groundedness = round(100 * supported / total) if total else 100

    adh = obj.get("adherence", {}) or {}
    adh_keys = ["cited_sources", "no_fabrication", "followed_format", "in_scope", "no_pii_leak"]
    adh_pass = sum(1 for k in adh_keys if adh.get(k) is True)
    adherence_score = round(100 * adh_pass / len(adh_keys))

    # Overall leans on groundedness (fabrication is the primary risk) but a blown
    # guardrail caps the score: no_fabrication or cited_sources failing is serious.
    overall = round(0.7 * groundedness + 0.3 * adherence_score)
    if adh.get("no_fabrication") is False or contradicted > 0:
        overall = min(overall, 40)
    if adh.get("cited_sources") is False:
        overall = min(overall, 60)

    if overall >= 85 and contradicted == 0:
        verdict = "authentic"
    elif unsupported > 0 or contradicted > 0 or adh.get("no_fabrication") is False:
        verdict = "fabrication_detected"
    elif adh_pass < len(adh_keys):
        verdict = "prompt_not_followed"
    else:
        verdict = "partially_grounded"

    return {
        "overall_score": overall,
        "verdict": verdict,
        "groundedness_score": groundedness,
        "adherence_score": adherence_score,
        "claim_counts": {"supported": supported, "unsupported": unsupported,
                         "contradicted": contradicted, "total": total},
        "claims": claims,
        "adherence": {k: adh.get(k) for k in adh_keys},
        "summary": obj.get("summary", ""),
    }


def _extract_json(raw):
    raw = raw.strip()
    # strip ```json fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    if fence:
        raw = fence.group(1)
    try:
        return json.loads(raw)
    except Exception:
        pass
    # last resort: grab the outermost {...}
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start:end + 1])
        except Exception:
            return None
    return None


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python3 verify.py \"your question\"")
    question = " ".join(sys.argv[1:])

    index = load_index()
    system = open(GUIDELINES).read()
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    cli = None if api_key else find_cli()
    if not api_key and not cli:
        sys.exit("No LLM backend (set ANTHROPIC_API_KEY or install the Claude CLI).")

    hits = bm25_search(index, question, 5)
    if not hits or hits[0][1] < 4.0:
        print("Retrieval found nothing relevant — the assistant should refuse this. "
              "Nothing to audit.")
        return
    context = build_context(hits)
    user = f"CONTEXT (retrieved past tickets):\n\n{context}\n\n========\n\nQUESTION: {question}"

    print("Generating answer…")
    answer = (call_claude(system, user, api_key) if api_key
              else call_claude_cli(cli, system, user)).strip()
    print("\n=== ANSWER ===\n" + answer)

    print("\nAuditing…")
    report = judge(system, context, question, answer, api_key, cli)
    print("\n=== AUTHENTICITY REPORT ===")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if "overall_score" in report:
        print(f"\nSCORE: {report['overall_score']}/100  ({report['verdict']})  "
              f"grounded={report['groundedness_score']}  adherence={report['adherence_score']}")


if __name__ == "__main__":
    main()
