"""Steps 4-5: similar historical incidents (LangChain + pgvector) and Gemini-backed resolution steps.
Output is advisory only: nothing here executes changes on any system."""
import json
import re

from .config import settings
from .db import query_df
from .embeddings import get_embeddings
from .safety import guard as _guard

_store = None
_splitter = None



def get_store():
    global _store
    if _store is None:
        from langchain_postgres import PGVector

        _store = PGVector(embeddings=get_embeddings(), collection_name=settings.vector_collection,
                          connection=settings.database_url, use_jsonb=True)
    return _store


def get_splitter():
    """Token-based splitting measured with the embedding model's own tokenizer."""
    global _splitter
    if _splitter is None:
        from langchain_text_splitters import RecursiveCharacterTextSplitter
        from transformers import AutoTokenizer

        tok = AutoTokenizer.from_pretrained(settings.embedding_model)
        _splitter = RecursiveCharacterTextSplitter.from_huggingface_tokenizer(
            tok, chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)
    return _splitter


def incident_text(title: str, description: str, resolution: str | None) -> str:
    return f"Title: {title}\nDescription: {description}\nResolution: {resolution or ''}"


def index_incident(inc: dict) -> int:
    """Index a RESOLVED incident (title + description + resolution notes)."""
    from langchain_core.documents import Document

    chunks = get_splitter().split_text(incident_text(inc["title"], inc["description"], inc.get("resolution_notes")))
    meta = {"incident_id": int(inc["id"]), "category": inc.get("category"), "severity": inc.get("severity")}
    docs = [Document(page_content=c, metadata=meta) for c in chunks]
    get_store().add_documents(docs, ids=[f"{inc['id']}-{i}" for i in range(len(docs))])
    return len(docs)


def find_similar(text: str, k: int | None = None, min_similarity: float = 0.3) -> list[dict]:
    k = k or settings.top_k
    hits = get_store().similarity_search_with_score(text, k=k * 3)  # score = cosine distance
    best: dict[int, float] = {}
    for doc, dist in hits:
        iid, sim = doc.metadata["incident_id"], 1 - dist
        if sim >= min_similarity and sim > best.get(iid, -1):
            best[iid] = sim
    ids = sorted(best, key=best.get, reverse=True)[:k]
    if not ids:
        return []
    rows = query_df(
        "SELECT id,title,category,severity,resolution_notes,created_at,resolved_at FROM incidents WHERE id = ANY(:ids)",
        {"ids": ids})
    out = []
    for iid in ids:
        r = rows[rows.id == iid]
        if r.empty:
            continue
        r = r.iloc[0]
        mins = (r.resolved_at - r.created_at).total_seconds() / 60 if r.resolved_at is not None else None
        out.append({"incident_id": int(iid), "similarity": round(best[iid], 3), "title": r.title,
                    "category": r.category, "severity": r.severity,
                    "resolution_notes": r.resolution_notes,
                    "resolution_minutes": round(mins, 1) if mins else None})
    return out


def _fallback(similar: list[dict]) -> list[dict]:
    steps = []
    for s in similar[:3]:
        if s.get("resolution_notes"):
            steps.append({"action": s["resolution_notes"], "rationale": f"Resolved similar incident #{s['incident_id']}",
                          "risk": "medium"})
    return steps or [{"action": "Collect diagnostics (active sessions, locks, error logs) and escalate to the DB team.",
                      "rationale": "No similar history found", "risk": "low"}]


def suggest_resolution(incident: dict, similar: list[dict]) -> dict:
    steps, source = None, "history_fallback"
    if settings.gemini_api_key:
        try:
            from google import genai
            from google.genai import types

            ctx = "\n\n".join(
                f"[#{s['incident_id']} sim={s['similarity']}] {s['title']}\nResolution: {s['resolution_notes']}"
                for s in similar) or "No similar incidents found."
            prompt = (
                "You are a senior database reliability engineer assisting an on-call team.\n"
                "Propose ordered resolution steps for the NEW incident, grounded in the SIMILAR resolved incidents. "
                "Prefer read-only diagnostics first. You only RECOMMEND; never claim a step was executed. "
                "If the history is not relevant, say so in the rationale instead of inventing facts.\n"
                'Return JSON: {"steps":[{"action":str,"rationale":str,"risk":"low|medium|high"}]}\n\n'
                f"NEW INCIDENT\nTitle: {incident['title']}\nDescription: {incident['description']}\n"
                f"Category: {incident.get('category')} Engine: {incident.get('engine')} "
                f"Environment: {incident.get('environment')}\n\nSIMILAR INCIDENTS\n{ctx}")
            client = genai.Client(api_key=settings.gemini_api_key)
            resp = client.models.generate_content(
                model=settings.gemini_model, contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2))
            steps, source = json.loads(resp.text)["steps"], "gemini"
        except Exception as e:  # network/quota/parse -> degrade gracefully
            source = f"history_fallback (gemini error: {type(e).__name__})"
    steps = _guard(steps or _fallback(similar))
    return {"source": source, "steps": steps,
            "notice": "Recommendations only. Steps with requires_approval=true must be reviewed and run by an engineer."}
