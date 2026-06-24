#!/usr/bin/env python3
"""
Tiny web UI for the Hiver support knowledge base (RAG).

  python3 serve.py            # then open http://localhost:8000

Zero dependencies — pure standard library http.server. Reuses the retrieval and
LLM-backend logic from ask.py, so all guardrails still live in system_prompt.md.
The browser asks a question, the server retrieves top-k tickets, grounds a prompt,
calls Claude (API key if set, else local Claude CLI), and returns a cited answer.
"""
import json, os, sys, html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ask import (
    load_index, bm25_search, build_context, find_cli,
    call_claude, call_claude_cli, GUIDELINES,
)
from verify import judge

PORT = int(os.environ.get("PORT", "8000"))
DEFAULT_K = 8
MIN_SCORE = 4.0

print("Loading index…")
INDEX = load_index()
SYSTEM = open(GUIDELINES).read()
API_KEY = os.environ.get("ANTHROPIC_API_KEY")
CLI = find_cli()
if API_KEY:
    print("Backend: Anthropic API")
elif CLI:
    print(f"Backend: local Claude CLI ({CLI})")
else:
    sys.exit("No backend available. Set ANTHROPIC_API_KEY or install the Claude CLI "
             "(npm i -g @anthropic-ai/claude-code && claude login).")


def answer(question, k=DEFAULT_K):
    hits = bm25_search(INDEX, question, k)
    if not hits or hits[0][1] < MIN_SCORE:
        return {"answer": "I'm not able to confirm this for your account from here — "
                          "let me connect you with a Hiver support specialist who can help.",
                "tickets": []}
    context = build_context(hits)
    user = (f"CONTEXT (retrieved past tickets):\n\n{context}\n\n"
            f"========\n\nQUESTION: {question}")
    if API_KEY:
        text = call_claude(SYSTEM, user, API_KEY)
    else:
        text = call_claude_cli(CLI, SYSTEM, user)
    tickets = [{"id": d["id"], "title": d["title"], "score": round(s, 2)}
               for d, s in hits]
    return {"answer": text.strip(), "tickets": tickets}


def verify_answer(question, answer, k=DEFAULT_K):
    """Re-retrieve the same context (BM25 is deterministic) and audit the answer."""
    hits = bm25_search(INDEX, question, k)
    if not hits or hits[0][1] < MIN_SCORE:
        return {"overall_score": None, "verdict": "no_context",
                "summary": "No relevant tickets were retrieved, so there is nothing "
                           "to ground an answer against."}
    context = build_context(hits)
    return judge(SYSTEM, context, question, answer, API_KEY, CLI)


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hiver Knowledge Base</title>
<style>
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  body { font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         max-width: 720px; margin: 0 auto; padding: 2.5rem 1.25rem; }
  h1 { font-size: 1.4rem; margin: 0 0 .25rem; }
  p.sub { color: #888; margin: 0 0 1.5rem; font-size: .9rem; }
  form { display: flex; gap: .5rem; }
  input { flex: 1; padding: .7rem .9rem; font-size: 1rem; border: 1px solid #ccc;
          border-radius: 8px; }
  button { padding: .7rem 1.2rem; font-size: 1rem; border: 0; border-radius: 8px;
           background: #2b6cff; color: #fff; cursor: pointer; }
  button:disabled { opacity: .5; cursor: default; }
  #answer { margin-top: 1.75rem; white-space: pre-wrap; }
  #tickets { margin-top: 1.5rem; font-size: .82rem; color: #888; }
  #tickets div { padding: .15rem 0; }
  .spin { color: #888; }
  #verifybtn { margin-top: 1.25rem; padding: .45rem .9rem; font-size: .85rem;
               background: transparent; color: #2b6cff; border: 1px solid #2b6cff;
               border-radius: 8px; }
  #verify { margin-top: 1.25rem; font-size: .88rem; border: 1px solid #8883;
            border-radius: 10px; padding: 1rem 1.1rem; }
  .badge { display: inline-block; font-weight: 700; padding: .2rem .6rem;
           border-radius: 6px; color: #fff; }
  .bars { margin: .6rem 0; }
  .bars div { margin: .2rem 0; }
  .checks span { display: inline-block; margin-right: .8rem; }
  .ok { color: #1a9c4a; } .bad { color: #d22; }
  details { margin-top: .6rem; } summary { cursor: pointer; color: #2b6cff; }
  .claim { padding: .35rem 0; border-top: 1px solid #8882; }
  .claim .q { color: #888; font-style: italic; }
</style>
</head>
<body>
  <h1>Hiver Knowledge Base</h1>
  <p class="sub">Ask a support question — grounded in past tickets.</p>
  <form id="f">
    <input id="q" name="q" placeholder="e.g. how do I verify a custom domain?" autofocus autocomplete="off">
    <button id="go" type="submit">Ask</button>
  </form>
  <div id="answer"></div>
  <div id="tickets"></div>
  <button id="verifybtn" type="button" style="display:none">🔍 Check authenticity</button>
  <div id="verify"></div>
<script>
const f = document.getElementById('f'), q = document.getElementById('q'),
      go = document.getElementById('go'), ans = document.getElementById('answer'),
      tix = document.getElementById('tickets'),
      vbtn = document.getElementById('verifybtn'), vout = document.getElementById('verify');
let last = {question: '', answer: ''};

f.addEventListener('submit', async (e) => {
  e.preventDefault();
  const question = q.value.trim();
  if (!question) return;
  go.disabled = true; ans.innerHTML = '<span class="spin">Thinking…</span>';
  tix.textContent = ''; vout.textContent = ''; vbtn.style.display = 'none';
  try {
    const r = await fetch('/ask', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({question})
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || 'request failed');
    ans.textContent = data.answer;
    last = {question, answer: data.answer};
    if (data.tickets && data.tickets.length) {
      // Sources panel intentionally hidden from the customer-facing UI — the
      // underlying tickets are internal and must never be shown to customers.
      vbtn.style.display = 'inline-block';
    }
  } catch (err) {
    ans.textContent = 'Error: ' + err.message;
  } finally {
    go.disabled = false;
  }
});

vbtn.addEventListener('click', async () => {
  vbtn.disabled = true;
  vout.innerHTML = '<span class="spin">Auditing the answer against the source tickets…</span>';
  try {
    const r = await fetch('/verify', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify(last)
    });
    const v = await r.json();
    if (!r.ok) throw new Error(v.error || 'verify failed');
    vout.innerHTML = renderReport(v);
  } catch (err) {
    vout.textContent = 'Verify error: ' + err.message;
  } finally {
    vbtn.disabled = false;
  }
});

function color(s) { return s >= 85 ? '#1a9c4a' : s >= 60 ? '#d98a00' : '#d22'; }
function esc(s) { return (s||'').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }

function renderReport(v) {
  if (v.overall_score == null)
    return `<em>${esc(v.summary || 'No context to verify against.')}</em>`;
  const c = v.claim_counts || {}, a = v.adherence || {};
  const chk = (k, label) => `<span class="${a[k] ? 'ok' : 'bad'}">${a[k] ? '✓' : '✗'} ${label}</span>`;
  const claims = (v.claims || []).map(cl => {
    const cls = cl.status === 'supported' ? 'ok' : 'bad';
    return `<div class="claim"><span class="${cls}">${cl.status}</span> — ${esc(cl.claim)}` +
           (cl.evidence ? `<div class="q">“${esc(cl.evidence)}”</div>` : '') + `</div>`;
  }).join('');
  return `
    <div><span class="badge" style="background:${color(v.overall_score)}">${v.overall_score}/100</span>
      &nbsp;<strong>${esc(v.verdict)}</strong></div>
    <div class="bars">
      <div>Groundedness (claims traceable to tickets): <strong>${v.groundedness_score}/100</strong></div>
      <div>Prompt adherence (followed the guardrails): <strong>${v.adherence_score}/100</strong></div>
    </div>
    <div>Claims: ${c.supported||0} supported · ${c.unsupported||0} unsupported · ${c.contradicted||0} contradicted</div>
    <div class="checks" style="margin-top:.5rem">
      ${chk('no_fabrication','no fabrication')} ${chk('cited_sources','cited sources')}
      ${chk('followed_format','format')} ${chk('in_scope','in scope')} ${chk('no_pii_leak','no PII leak')}
    </div>
    <p style="margin:.7rem 0 0">${esc(v.summary)}</p>
    <details><summary>Per-claim evidence (${(v.claims||[]).length})</summary>${claims}</details>`;
}
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html")
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path not in ("/ask", "/verify"):
            return self._send(404, json.dumps({"error": "not found"}))
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or "{}")
            question = (payload.get("question") or "").strip()
            if not question:
                return self._send(400, json.dumps({"error": "empty question"}))
            if self.path == "/ask":
                self._send(200, json.dumps(answer(question)))
            else:
                ans = (payload.get("answer") or "").strip()
                if not ans:
                    return self._send(400, json.dumps({"error": "empty answer"}))
                self._send(200, json.dumps(verify_answer(question, ans)))
        except Exception as e:
            self._send(500, json.dumps({"error": str(e)}))

    def log_message(self, *a):  # quieter console
        pass


if __name__ == "__main__":
    print(f"Serving on http://localhost:{PORT}  (Ctrl-C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
