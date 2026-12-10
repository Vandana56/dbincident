"""Automated postmortem DRAFTS: facts are gathered from the database (timeline, detection, escalation, RCA, audit trail);
the markdown is rendered deterministically, with an optional Gemini-written executive summary based only on those facts."""
import json

ACTION_HINTS = {
    "connection_exhaustion": "Alert at 70% connection usage and review pool sizing per service.",
    "deadlock": "Review lock ordering in the involved code paths; alert on idle-in-transaction > 5 min.",
    "slow_query": "Review the offending query plan and add an index or rewrite; alert on queries > 5 min.",
    "replication_lag": "Alert on replication lag > 30 s and review bulk-write scheduling.",
    "storage_full": "Add disk-usage alerts at 80% and review retention/partitioning.",
    "backup_failure": "Add a backup success alert and schedule periodic restore tests.",
    "corruption": "Review storage health, enable data checksums, and validate restore procedures.",
    "availability": "Review failover procedure and add synthetic connectivity checks.",
}


def _mins(a, b):
    return None if a is None or b is None else round((b - a).total_seconds() / 60, 1)


def gather_facts(iid: int) -> dict:
    from .db import query_df, records

    inc = query_df("SELECT * FROM incidents WHERE id=:i", {"i": iid})
    if inc.empty:
        raise KeyError(iid)
    i = inc.iloc[0]
    ev = query_df("SELECT event_type, from_status, to_status, at FROM incident_events WHERE incident_id=:i ORDER BY at", {"i": iid})
    an = query_df("SELECT metric, detected_at, reason FROM anomalies WHERE incident_id=:i ORDER BY id LIMIT 1", {"i": iid})
    esc = query_df("SELECT level, reason, at FROM escalations WHERE incident_id=:i ORDER BY at", {"i": iid})
    aud = query_df("SELECT at, actor, action FROM audit_log WHERE entity='incident' AND entity_id=:i ORDER BY at LIMIT 60", {"i": str(iid)})
    from . import rca
    report = rca.get_latest(iid)
    ack = ev[ev.event_type == "ack"]["at"].min() if not ev.empty else None
    mitig = ev[(ev.event_type == "status_change") & (ev.to_status == "mitigated")]["at"].min() if not ev.empty else None
    detected = an.detected_at.iloc[0] if not an.empty else None
    return {
        "id": iid, "title": i.title, "description": i.description, "severity": i.severity, "category": i.category,
        "source": i.source, "environment": i.environment, "affected_users": int(i.affected_users),
        "resolution_notes": i.resolution_notes, "created_at": i.created_at, "resolved_at": i.resolved_at, "sla_deadline": i.sla_deadline,
        "detected_by": "monitoring" if not an.empty else "manual report",
        "anomaly": records(an)[0] if not an.empty else None,
        "minutes": {"detect_to_incident": _mins(detected, i.created_at),
                    "to_acknowledge": _mins(i.created_at, ack if ack == ack else None),
                    "to_mitigate": _mins(i.created_at, mitig if mitig == mitig else None),
                    "to_resolve": _mins(i.created_at, i.resolved_at if i.resolved_at == i.resolved_at else None)},
        "sla_met": None if i.resolved_at != i.resolved_at else bool(i.resolved_at <= i.sla_deadline),
        "sla_overrun_min": None if i.resolved_at != i.resolved_at else max(0.0, _mins(i.sla_deadline, i.resolved_at)),
        "max_level": int(esc.level.max()) if not esc.empty else 0,
        "escalations": records(esc), "events": records(ev), "audit": records(aud),
        "rca": report["hypotheses"][:2] if report else [],
    }


def render(f: dict, summary: str | None = None) -> str:
    m, L = f["minutes"], []
    g = lambda x: "n/a" if x is None else f"{x} min"
    went_well, improve = [], []
    if f["detected_by"] == "monitoring":
        went_well.append("Detected automatically by monitoring before any user report.")
    else:
        improve.append("Detected by manual report - add a monitor/alert for this failure mode.")
    if m["to_acknowledge"] is not None:
        (went_well if m["to_acknowledge"] <= 10 else improve).append(f"Acknowledged after {m['to_acknowledge']} min.")
    else:
        improve.append("Incident was never acknowledged in the system.")
    if f["sla_met"] is True:
        went_well.append("Resolved within SLA.")
    elif f["sla_met"] is False:
        improve.append(f"SLA breached by {f['sla_overrun_min']:.0f} min.")
    if f["max_level"] >= 3:
        improve.append("Escalated to L3 (duty manager): review whether earlier lead involvement would have helped.")
    actions = [ACTION_HINTS[f["category"]]] if f.get("category") in ACTION_HINTS else []
    actions.append("Record the confirmed root cause and add it to the incident knowledge base (done automatically on resolve).")

    L += [f"# Postmortem (DRAFT): #{f['id']} {f['title']}", "",
          "> Auto-generated draft. Review and correct before sharing; confidence values are heuristic.", "",
          "## Summary", summary or f"{f['severity']} {f['category'] or 'database'} incident in {f['environment']} "
          f"({f['affected_users']} users affected). Detected by {f['detected_by']}; "
          + (f"resolved after {g(m['to_resolve'])}." if m["to_resolve"] is not None else "not yet resolved."), "",
          "## Response metrics", "| Metric | Value |", "|---|---|",
          f"| Detection to incident | {g(m['detect_to_incident'])} |", f"| Time to acknowledge | {g(m['to_acknowledge'])} |",
          f"| Time to mitigate | {g(m['to_mitigate'])} |", f"| Time to resolve | {g(m['to_resolve'])} |",
          f"| SLA | {'met' if f['sla_met'] else 'breached' if f['sla_met'] is False else 'n/a'} |",
          f"| Highest escalation level | L{f['max_level']} |", "", "## Timeline"]
    L.append(f"- {f['created_at']:%Y-%m-%d %H:%M} UTC - incident created ({f['detected_by']})")
    for e in f["events"]:
        if e["event_type"] != "created":
            L.append(f"- {e['at'][:16].replace('T', ' ')} UTC - {e['event_type'].replace('_', ' ')}" + (f" -> {e['to_status']}" if e["to_status"] else ""))
    for e in f["escalations"]:
        L.append(f"- {e['at'][:16].replace('T', ' ')} UTC - escalated to L{e['level']}: {e['reason']}")
    L += ["", "## Root cause"]
    if f["rca"]:
        for h in f["rca"]:
            L.append(f"- **{h['cause']}** (heuristic confidence {h['confidence']:.0%})")
            L += [f"  - {x['detail']}" for x in h["evidence"][:4]]
    L.append(f"- Engineer's resolution notes: {f['resolution_notes'] or 'not recorded'}")
    L += ["", "## What went well"] + [f"- {x}" for x in went_well or ["(nothing recorded)"]]
    L += ["", "## What could improve"] + [f"- {x}" for x in improve or ["(nothing recorded)"]]
    L += ["", "## Suggested action items (owners and dates to be assigned)"] + [f"- [ ] {a}" for a in actions]
    L += ["", "## Audit trail (excerpt)"] + [f"- {a['at'][:16].replace('T', ' ')} {a['actor']}: {a['action']}" for a in f["audit"][:15]]
    return "\n".join(L)


def generate(iid: int, actor: str = "anonymous") -> dict:
    from sqlalchemy import text
    from . import audit, llm
    from .db import engine

    f = gather_facts(iid)
    brief = {k: f[k] for k in ("title", "severity", "category", "detected_by", "minutes", "sla_met", "rca", "resolution_notes")}
    summary = llm.generate("Write a 3-4 sentence neutral executive summary for a postmortem, using ONLY these facts. "
                           f"Do not speculate.\n{json.dumps(brief, default=str)}")
    md = render(f, summary.strip() if summary else None)
    with engine.begin() as c:
        c.execute(text("""INSERT INTO postmortems(incident_id,markdown,facts) VALUES(:i,:m,CAST(:f AS jsonb))
            ON CONFLICT (incident_id) DO UPDATE SET markdown=EXCLUDED.markdown, facts=EXCLUDED.facts, generated_at=now()"""),
            {"i": iid, "m": md, "f": json.dumps(f, default=str)})
    audit.log("postmortem_generated", "incident", iid, {"llm_summary": bool(summary)}, actor=actor)
    return {"incident_id": iid, "markdown": md}


def get(iid: int) -> dict | None:
    from .db import query_df, records

    df = query_df("SELECT incident_id, markdown, generated_at FROM postmortems WHERE incident_id=:i", {"i": iid})
    return records(df)[0] if not df.empty else None
