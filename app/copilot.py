"""AI Incident Copilot: answers engineer questions grounded in (a) the incident, (b) live metrics, (c) RCA evidence,
(d) similar resolved incidents (RAG). Advisory only; disruptive suggestions are flagged for approval."""
from . import llm
from .safety import RISKY


def build_context(question: str, incident_id: int | None) -> tuple[str, list[dict], dict | None]:
    from .db import query_df
    from . import rag, rca

    parts, rep, text_for_search = [], None, question
    if incident_id:
        i = query_df("SELECT title, description, severity, category, status, environment FROM incidents WHERE id=:i", {"i": incident_id})
        if not i.empty:
            r = i.iloc[0]
            parts.append(f"INCIDENT #{incident_id}: {r.title}\n{r.description}\nseverity={r.severity} category={r.category} status={r.status} env={r.environment}")
            text_for_search = f"{r.title}\n{r.description}\n{question}"
        rep = rca.get_latest(incident_id)
        if rep:
            hs = "\n".join(f"- {h['cause']} (confidence {h['confidence']}): " + "; ".join(e["detail"] for e in h["evidence"][:4]) for h in rep["hypotheses"])
            parts.append("ROOT-CAUSE EVIDENCE:\n" + hs)
    try:
        similar = rag.find_similar(text_for_search, k=4)
    except Exception:
        similar = []
    if similar:
        parts.append("SIMILAR RESOLVED INCIDENTS:\n" + "\n".join(
            f"- #{s['incident_id']} {s['title']} (similarity {s['similarity']}): {s['resolution_notes']}" for s in similar))
    return "\n\n".join(parts), similar, rep


def ask(question: str, incident_id: int | None = None) -> dict:
    ctx, similar, rep = build_context(question, incident_id)
    prompt = ("You are an expert database incident copilot helping an on-call engineer. Answer ONLY from the context below; "
              "if the context is insufficient, say what is missing. Be concise and practical. You can only recommend: never say "
              "you executed anything. Mark any disruptive step (kill, restart, failover, restore, drop, alter) as requiring "
              f"human approval.\n\nCONTEXT:\n{ctx or '(none)'}\n\nQUESTION: {question}")
    answer = llm.generate(prompt, temperature=0.3)
    source = "gemini"
    if not answer:
        source = "fallback"
        bits = []
        if rep:
            bits.append("Most likely cause from collected evidence: " + rep["hypotheses"][0]["cause"] + ".")
        bits += [f"Incident #{s['incident_id']} ({s['title']}) was resolved by: {s['resolution_notes']}" for s in similar[:2]]
        answer = " ".join(bits) or "No related context found. Add GEMINI_API_KEY for free-form answers."
    risky = bool(RISKY.search(answer))
    return {"answer": answer, "source": source, "needs_approval_notice": risky,
            "sources": [{"incident_id": s["incident_id"], "title": s["title"], "similarity": s["similarity"]} for s in similar]}
