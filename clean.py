import json, re, html
from urllib.parse import urlparse

SRC = "conversations.json"

# ---------- text cleaning ----------
# Markers that indicate the start of quoted history / appended noise.
# We truncate the message at the EARLIEST marker found (emails are top-posted).
QUOTE_PATTERNS = [
    re.compile(r"How satisfied are you with our service\?"),
    re.compile(r"\nOn\s+.{0,250}?\bwrote:", re.DOTALL),
    re.compile(r"\nEm\s+.{0,250}?\bescreveu:", re.DOTALL),
    re.compile(r"\nLe\s+.{0,250}?\ba\s+écrit\s*:", re.DOTALL),  # French
    re.compile(r"\n-{2,}\s*Original Message\s*-{2,}", re.IGNORECASE),
    re.compile(r"\n-{2,}\s*Forwarded message\s*-{2,}", re.IGNORECASE),
    re.compile(r"\nFrom:\s.+?\nSent:\s", re.DOTALL),
    re.compile(r"\nFrom:\s.+?\nTo:\s", re.DOTALL),
    re.compile(r"\n>\s?"),  # first quoted line
]

SIG_RE = re.compile(
    r"\n+(?:thanks|thank you|regards|best regards|best|warm regards|kind regards|cheers|sincerely)[,!.]?\s*\n",
    re.IGNORECASE,
)
ADVISOR_RE = re.compile(r"(.*?)\n[^\n]*\|\s*Hiver Support", re.DOTALL)
URL_ANGLE_RE = re.compile(r"<https?://[^>]+>")
URL_BARE_RE = re.compile(r"https?://\S+")
FEEDBACK_WORDS_RE = re.compile(r"\bNot satisfied\s*Okay\s*Satisfied\b", re.IGNORECASE)

def normalize_ws(s: str) -> str:
    s = s.replace("\xa0", " ").replace("‌", "").replace("​", "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()

def strip_quoted(text: str) -> str:
    cut = len(text)
    for pat in QUOTE_PATTERNS:
        m = pat.search(text)
        if m and m.start() < cut:
            cut = m.start()
    return text[:cut]

def extract_signature(text: str):
    """Return (body, agent_name). Splits off trailing sign-off block."""
    name = None
    m = ADVISOR_RE.search(text)
    # find sign-off
    sig = SIG_RE.search(text)
    if sig:
        body = text[:sig.start()].strip()
        tail = text[sig.start():]
        # agent name = first non-empty line after the sign-off word
        lines = [l.strip() for l in tail.split("\n") if l.strip()]
        if len(lines) >= 2:
            cand = lines[1]
            if cand and "|" not in cand and "@" not in cand and len(cand) < 60:
                name = cand
        return body, name
    return text, name

def clean_message(raw: str):
    t = raw.replace("\r\n", "\n").replace("\r", "\n")
    t = strip_quoted(t)
    t = URL_ANGLE_RE.sub("", t)
    t = FEEDBACK_WORDS_RE.sub("", t)
    t = html.unescape(t)
    t = normalize_ws(t)
    body, agent_name = extract_signature(t)
    body = normalize_ws(body)
    # strip leftover bare tracking/feedback links but keep meaningful URLs
    return body, agent_name

# ---------- helpers ----------
def domain_of(email: str):
    email = (email or "").strip().lower()
    if "@" in email:
        return email.split("@")[-1]
    return ""

def main():
    with open(SRC) as f:
        data = json.load(f)

    cleaned = []
    for t in data:
        # derive customer email if missing
        cust = (t.get("customer") or "").strip().lower()
        if not cust:
            for m in t["messages"]:
                if m["role"] == "customer" and "@" in m.get("from",""):
                    cust = m["from"].strip().lower(); break
        domain = domain_of(cust)

        msgs = []
        for i, m in enumerate(t["messages"]):
            body, agent_name = clean_message(m["text"])
            if not body:
                continue
            msgs.append({
                "seq": len(msgs)+1,
                "role": m["role"],
                "from": m["from"],
                "to": m["to"],
                "date": m["date"],
                "agent_name": agent_name if m["role"]=="agent" else None,
                "text": body,
            })

        subj = re.sub(r"^(re|fwd?|fw)\s*:\s*", "", t["subject"].strip(), flags=re.IGNORECASE).strip()
        cleaned.append({
            "threadId": t["threadId"],
            "subject": subj,
            "subject_raw": t["subject"],
            "customer_email": cust,
            "customer_domain": domain,
            "num_messages": len(msgs),
            "first_date": t["messages"][0]["date"] if t["messages"] else None,
            "last_date": t["messages"][-1]["date"] if t["messages"] else None,
            "messages": msgs,
        })

    with open("conversations_clean.json", "w") as f:
        json.dump(cleaned, f, ensure_ascii=False, indent=2)

    # quick stats
    tot_msgs = sum(c["num_messages"] for c in cleaned)
    dropped = 1093 - tot_msgs
    print("threads:", len(cleaned))
    print("messages kept:", tot_msgs, "| dropped empty:", dropped)
    print("threads with resolved customer email:", sum(1 for c in cleaned if c["customer_email"]))
    # sample
    print("\n=== SAMPLE CLEANED THREAD ===")
    c = cleaned[0]
    print("Subject:", c["subject"], "| Domain:", c["customer_domain"])
    for m in c["messages"][:3]:
        print("-"*30, m["role"], m["agent_name"] or "")
        print(m["text"][:500])

if __name__ == "__main__":
    main()

# ===================== ENRICH + EXPORTS =====================
import csv, collections

CATEGORIES = {
    "Billing & Renewal": ["renewal","invoice","billing","payment","credit card","declined","charge","refund","subscription","upgrade","downgrade","plan","pricing","seat","bucket","quote"],
    "Trial & Account": ["trial","free trial","extend","activate","account","sign up","signup","onboard"],
    "Integrations": ["integration","netsuite","woocommerce","woo commerce","aircall","api","webhook","zapier","salesforce","slack","jira","shopify","sync"],
    "Automation & Rules": ["automation","rule","workflow","trigger","auto-assign","round robin","assignment","sla"],
    "Shared Inbox & Email": ["shared inbox","mailbox","compose","from address","alias","signature","conversation","thread","collision"],
    "Custom Domain & Setup": ["custom domain","verify","verification","dns","spf","dkim","domain"],
    "Import & Migration": ["import","migration","migrate","export","old email"],
    "Reports & Analytics": ["report","analytics","dashboard","metric","log","views"],
    "Permissions & Users": ["permission","role","admin","user","access","add user","remove user"],
    "Mobile App": ["mobile app","android","ios","mobile application","app crash"],
    "Training & Demo": ["training","demo","recording","walkthrough","onboarding call","meeting"],
    "Bug / Issue": ["issue","error","bug","not working","broken","fail","problem","unable"],
}

def categorize(text):
    t = text.lower()
    hits = []
    for cat, kws in CATEGORIES.items():
        score = sum(t.count(k) for k in kws)
        if score:
            hits.append((score, cat))
    hits.sort(reverse=True)
    return [c for _, c in hits[:2]] if hits else ["Uncategorized"]

with open("conversations_clean.json") as f:
    cleaned = json.load(f)

cat_counter = collections.Counter()
domain_counter = collections.Counter()
rows = []
for c in cleaned:
    blob = c["subject"] + " " + " ".join(m["text"] for m in c["messages"])
    cats = categorize(blob)
    c["categories"] = cats
    cat_counter[cats[0]] += 1
    if c["customer_domain"]:
        domain_counter[c["customer_domain"]] += 1
    first_cust = next((m["text"] for m in c["messages"] if m["role"]=="customer"), "")
    last_agent = next((m["text"] for m in reversed(c["messages"]) if m["role"]=="agent"), "")
    rows.append({
        "threadId": c["threadId"],
        "subject": c["subject"],
        "domain": c["customer_domain"],
        "category": cats[0],
        "categories": "; ".join(cats),
        "num_messages": c["num_messages"],
        "customer_first_message": first_cust[:1000],
        "agent_resolution": last_agent[:1000],
    })

# re-save enriched clean json
with open("conversations_clean.json","w") as f:
    json.dump(cleaned, f, ensure_ascii=False, indent=2)

# RAG-ready JSONL: one record per thread, flattened
with open("knowledge_base.jsonl","w") as f:
    for c in cleaned:
        transcript = "\n".join(f"[{m['role'].upper()}] {m['text']}" for m in c["messages"])
        rec = {
            "id": c["threadId"],
            "title": c["subject"],
            "domain": c["customer_domain"],
            "categories": c["categories"],
            "content": transcript,
        }
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

# CSV summary for humans / spreadsheets
with open("knowledge_base_summary.csv","w",newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader(); w.writerows(rows)

print("\n=== CATEGORY DISTRIBUTION ===")
for cat, n in cat_counter.most_common():
    print(f"  {n:3d}  {cat}")
print("\n=== TOP CUSTOMER DOMAINS ===")
for d, n in domain_counter.most_common(12):
    print(f"  {n:2d}  {d}")
print("\nWrote: conversations_clean.json, knowledge_base.jsonl, knowledge_base_summary.csv")
