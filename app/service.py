"""Orchestrates the full recommend-only pipeline."""
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import text

from . import audit, sla
from .analytics import summary  # noqa: F401  (re-export convenience)
from .classifier import classify
from .config import settings
from .db import engine, query_df, records
from .ml.features import compute_features
from .ml.predict import predict_breach
from .rag import find_similar, incident_text, index_incident, suggest_resolution
from .routing import recommend
from .severity import predict_severity

INC_COLS = """id, category, severity, environment, affected_users, team_id, initial_assignee_id,
              created_at, resolved_at, sla_deadline"""


def load_frames():
    return (query_df(f"SELECT {INC_COLS} FROM incidents WHERE source <> 'simulation'"),
            query_df("SELECT incident_id, event_type, at FROM incident_events"))


def analyze(p: dict, persist: bool = False, source: str = "manual", actor: str = "anonymous") -> dict:
    now = datetime.now(timezone.utc)
    full_text = f"{p['title']}\n{p['description']}"
    cls = classify(full_text, p.get("db_engine"))
    if p.get("category_hint"):  # raised by monitoring: already known to be a database signal
        cls.update(is_database=True, subtype=p["category_hint"], confidence=1.0)
    if not cls["is_database"]:
        return {"classification": cls, "message": "Not identified as a database incident; no DB workflow applied."}

    sev = predict_severity(full_text, p["environment"], p["affected_users"], cls["subtype"])
    deadline = sla.deadline(now, sev["severity"])
    routing = recommend(cls["subtype"], cls["engine"])
    similar = find_similar(full_text)

    inc_df, ev_df = load_frames()
    top = routing["engineers"][0]["id"] if routing and routing["engineers"] else None
    row = {"id": None, "category": cls["subtype"], "severity": sev["severity"],
           "initial_assignee_id": top, "team_id": routing["team_id"] if routing else None,
           "created_at": now, "sla_deadline": deadline,
           "affected_users": p["affected_users"], "environment": p["environment"]}
    feats = compute_features(row, now, inc_df, ev_df)
    breach = predict_breach(feats)
    resolution = suggest_resolution({**p, "category": cls["subtype"], "engine": cls["engine"]}, similar)

    out = {"classification": cls, "severity": sev, "recommended_team": routing,
           "sla": sla.sla_state(now, deadline, now, breach["probability"]),
           "breach_prediction": breach, "features_used": {k: (None if pd.isna(v) else v) for k, v in feats.items()},
           "similar_incidents": similar, "resolution": resolution}
    if persist:
        out["incident_id"] = _insert(p, cls, sev, routing, now, deadline, source)
        audit.log("incident_created", "incident", out["incident_id"],
                  {"source": source, "severity": sev["severity"], "category": cls["subtype"]}, actor=actor)
        if source == "manual":  # monitoring flow runs RCA/escalation itself, with its richer evidence
            try:
                from . import escalation, rca
                rca.run_for_incident(out["incident_id"])
                escalation.evaluate(out["incident_id"])
            except Exception:
                import logging; logging.getLogger(__name__).exception("post-create RCA/escalation failed")
    return out


def _insert(p, cls, sev, routing, now, deadline, source="manual") -> int:
    with engine.begin() as c:
        iid = c.execute(text("""INSERT INTO incidents(title,description,category,db_engine,environment,severity,
            affected_users,team_id,created_at,sla_deadline,source) VALUES(:t,:d,:c,:e,:env,:s,:u,:team,:now,:dl,:src) RETURNING id"""),
            {"t": p["title"], "d": p["description"], "c": cls["subtype"], "e": cls["engine"], "env": p["environment"],
             "s": sev["severity"], "u": p["affected_users"], "team": routing["team_id"] if routing else None,
             "now": now, "dl": deadline, "src": source}).scalar_one()
        c.execute(text("INSERT INTO incident_events(incident_id,event_type,to_status,at) VALUES(:i,'created','open',:n)"),
                  {"i": iid, "n": now})
    return iid


def update_incident(iid: int, status: str, assignee_id: int | None = None, resolution_notes: str | None = None, actor: str = "anonymous") -> dict:
    now = datetime.now(timezone.utc)
    with engine.begin() as c:
        cur = c.execute(text("SELECT status FROM incidents WHERE id=:i"), {"i": iid}).scalar_one_or_none()
        if cur is None:
            raise KeyError(iid)
        c.execute(text("INSERT INTO incident_events(incident_id,event_type,from_status,to_status,at) "
                       "VALUES(:i,'status_change',:f,:t,:n)"), {"i": iid, "f": cur, "t": status, "n": now})
        c.execute(text("UPDATE incidents SET status=:s, initial_assignee_id=COALESCE(initial_assignee_id,:a) WHERE id=:i"),
                  {"s": status, "a": assignee_id, "i": iid})
        if assignee_id:
            c.execute(text("INSERT INTO incident_events(incident_id,event_type,to_status,at) "
                           "VALUES(:i,'assignment',:a,:n)"), {"i": iid, "a": str(assignee_id), "n": now})
        if status == "resolved":
            c.execute(text("UPDATE incidents SET resolved_at=:n, resolution_notes=:r WHERE id=:i"),
                      {"n": now, "r": resolution_notes, "i": iid})
    audit.log("status_changed", "incident", iid, {"from": cur, "to": status, "assignee_id": assignee_id}, actor=actor)
    if status == "resolved":  # feed history back into the vector store
        r = query_df("SELECT id,title,description,resolution_notes,category,severity FROM incidents WHERE id=:i", {"i": iid})
        index_incident(r.iloc[0].to_dict())
    return {"incident_id": iid, "status": status}


def open_incident_risk() -> list[dict]:
    inc, ev = load_frames()
    titles = dict(zip(*[query_df("SELECT id, title FROM incidents")[c] for c in ("id", "title")]))
    now, out = pd.Timestamp(datetime.now(timezone.utc)), []
    for _, r in inc[inc.resolved_at.isna()].iterrows():
        b = predict_breach(compute_features(r.to_dict(), now, inc, ev))
        out.append({"incident_id": int(r.id), "title": titles.get(int(r.id), ""), "severity": r.severity, "breach_probability": b["probability"],
                    **sla.sla_state(r.created_at, r.sla_deadline, now.to_pydatetime(), b["probability"])})
    return sorted(out, key=lambda x: -x["breach_probability"])


def list_incidents(status=None, severity=None, q=None, limit=100) -> list[dict]:
    where, params = ["1=1"], {"lim": min(limit, 500)}
    if status == "open":
        where.append("i.resolved_at IS NULL")
    elif status:
        where.append("i.status = :st"); params["st"] = status
    if severity:
        where.append("i.severity = :sev"); params["sev"] = severity
    if q:
        where.append("(i.title ILIKE :q OR i.description ILIKE :q)"); params["q"] = f"%{q}%"
    df = query_df(f"""SELECT i.id, i.title, i.category, i.db_engine, i.severity, i.status, i.affected_users,
        i.created_at, i.resolved_at, i.sla_deadline, t.name AS team, e.name AS assignee
        FROM incidents i LEFT JOIN teams t ON t.id=i.team_id LEFT JOIN engineers e ON e.id=i.initial_assignee_id
        WHERE {' AND '.join(where)} ORDER BY i.created_at DESC LIMIT :lim""", params)
    now = datetime.now(timezone.utc)
    out = records(df)
    for r, (_, row) in zip(out, df.iterrows()):
        r["sla"] = (sla.sla_state(row.created_at, row.sla_deadline, now)
                    if pd.isna(row.resolved_at) else
                    {"state": "breached" if row.resolved_at > row.sla_deadline else "met"})
    return out


def get_incident(iid: int) -> dict | None:
    df = query_df("""SELECT i.*, t.name AS team, e.name AS assignee, i.team_id
        FROM incidents i LEFT JOIN teams t ON t.id=i.team_id LEFT JOIN engineers e ON e.id=i.initial_assignee_id
        WHERE i.id=:i""", {"i": iid})
    if df.empty:
        return None
    out = records(df)[0]
    out["events"] = records(query_df("SELECT event_type, from_status, to_status, at FROM incident_events "
                                     "WHERE incident_id=:i ORDER BY at", {"i": iid}))
    if out.get("resolved_at") is None:
        out["sla"] = sla.sla_state(df.iloc[0].created_at, df.iloc[0].sla_deadline)
    return out


def incident_risk(iid: int) -> dict:
    """Current SLA state + calibrated breach probability for one incident."""
    inc, ev = load_frames()
    r = inc[inc.id == iid]
    if r.empty:
        raise KeyError(iid)
    r = r.iloc[0]
    now = datetime.now(timezone.utc)
    b = predict_breach(compute_features(r.to_dict(), pd.Timestamp(now), inc, ev))
    return {**b, **sla.sla_state(r.created_at, r.sla_deadline, now, b["probability"])}


def correct_incident(iid: int, severity: str | None, category: str | None, actor: str) -> dict:
    """Human correction of a prediction. Corrected rows become training labels for the severity model."""
    if severity and severity not in ("P1", "P2", "P3", "P4"):
        raise ValueError("severity must be P1-P4")
    with engine.begin() as c:
        old = c.execute(text("SELECT severity, category FROM incidents WHERE id=:i"), {"i": iid}).mappings().one_or_none()
        if old is None:
            raise KeyError(iid)
        c.execute(text("UPDATE incidents SET severity=COALESCE(:s,severity), category=COALESCE(:c,category), "
                       "source=CASE WHEN source='monitoring' THEN 'manual' ELSE source END WHERE id=:i"),
                  {"s": severity, "c": category, "i": iid})
    audit.log("prediction_corrected", "incident", iid, {"from": dict(old), "to": {"severity": severity, "category": category}}, actor=actor)
    return {"incident_id": iid, "severity": severity or old["severity"], "category": category or old["category"]}
