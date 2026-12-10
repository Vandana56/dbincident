"""Intelligent escalation: severity policy + unacknowledged time + SLA state + predicted breach probability.
Levels: L1 on-call engineer(s) of the team, L2 team lead, L3 duty manager. Only ever escalates UP, once per level."""
import logging

log = logging.getLogger(__name__)

# minutes an incident may stay UNACKNOWLEDGED before reaching each level
POLICY = {"P1": {2: 0, 3: 15}, "P2": {2: 30, 3: 90}, "P3": {2: 120}, "P4": {}}
BREACH_PROB_TRIGGER = 0.7


def desired_level(severity: str, minutes_open: float, acked: bool, sla_state: str, breach_prob: float | None) -> dict[int, str]:
    """Pure policy function -> {level: reason} for every level that should have been notified by now."""
    needs = {1: "new incident"}
    if not acked:
        for lvl, after in POLICY.get(severity, {}).items():
            if minutes_open >= after:
                needs[lvl] = (f"{severity} policy: immediate lead notification" if after == 0
                              else f"{severity} policy: unacknowledged for {minutes_open:.0f} min (limit {after} min)")
    if sla_state == "breached":
        lvl = 3 if severity in ("P1", "P2") else 2
        needs[lvl] = needs.get(lvl, "") or "SLA deadline breached"
        needs.setdefault(2, "SLA deadline breached")
    elif sla_state == "at_risk" or (breach_prob is not None and breach_prob >= BREACH_PROB_TRIGGER):
        needs.setdefault(2, "SLA at risk" + (f" (breach probability {breach_prob:.0%})" if breach_prob is not None else ""))
    return needs


def _recipients(level: int, team_id):
    from .db import query_df

    if level == 1:
        df = query_df("SELECT id,name,email,on_call,role FROM engineers WHERE team_id=:t AND role='engineer' ORDER BY on_call DESC", {"t": team_id})
        oncall = df[df.on_call]
        df = oncall if len(oncall) else df.head(2)
    elif level == 2:
        df = query_df("SELECT id,name,email,on_call,role FROM engineers WHERE role='lead' ORDER BY (team_id = :t) DESC", {"t": team_id}).head(1)
    else:
        df = query_df("SELECT id,name,email,on_call,role FROM engineers WHERE role='manager'").head(1)
    return df.to_dict("records")


def is_acked(iid: int) -> bool:
    from .db import query_df

    return not query_df("SELECT 1 FROM incident_events WHERE incident_id=:i AND event_type='ack' LIMIT 1", {"i": iid}).empty


def evaluate(iid: int) -> list[int]:
    """Idempotent: notifies any newly-required levels and records them. Returns the levels newly escalated."""
    from sqlalchemy import text
    from datetime import datetime, timezone
    from . import audit, notify, rca, service, sla
    from .db import engine, query_df

    inc = query_df("SELECT id,title,severity,status,team_id,created_at,resolved_at,sla_deadline FROM incidents WHERE id=:i", {"i": iid})
    if inc.empty or inc.resolved_at.notna().iloc[0]:
        return []
    r = inc.iloc[0]
    now = datetime.now(timezone.utc)
    try:
        risk = service.incident_risk(iid)
    except Exception:
        risk = {**sla.sla_state(r.created_at, r.sla_deadline, now), "probability": None}
    needs = desired_level(r.severity, (now - r.created_at).total_seconds() / 60, is_acked(iid), risk["state"], risk.get("probability"))
    current = query_df("SELECT COALESCE(max(level),0) AS m FROM escalations WHERE incident_id=:i", {"i": iid}).m.iloc[0]
    target = max(needs)
    done = []
    top = None
    try:
        rep = rca.get_latest(iid)
        top = rep["hypotheses"][0] if rep else None
    except Exception:
        pass
    for lvl in range(int(current) + 1, target + 1):
        reason = needs.get(lvl, f"escalated through L{lvl} on the way to L{target}")
        recips = _recipients(lvl, None if r.team_id != r.team_id else int(r.team_id))
        subject, body = notify.compose(r.to_dict() | {"id": iid}, lvl, reason, risk, top)
        notify.send(iid, lvl, recips, subject, body)
        with engine.begin() as c:
            c.execute(text("INSERT INTO escalations(incident_id,level,reason) VALUES(:i,:l,:r)"), {"i": iid, "l": lvl, "r": reason})
        audit.log("escalated", "incident", iid, {"level": lvl, "reason": reason, "recipients": [x["name"] for x in recips]}, actor="escalation")
        done.append(lvl)
    return done


def run_cycle():
    from .db import query_df

    for iid in query_df("SELECT id FROM incidents WHERE resolved_at IS NULL").id:
        try:
            evaluate(int(iid))
        except Exception:
            log.exception("escalation failed for %s", iid)


def acknowledge(iid: int, actor: str) -> dict:
    from datetime import datetime, timezone
    from sqlalchemy import text
    from . import audit
    from .db import engine

    if is_acked(iid):
        return {"incident_id": iid, "acknowledged": True, "already": True}
    now = datetime.now(timezone.utc)
    with engine.begin() as c:
        c.execute(text("INSERT INTO incident_events(incident_id,event_type,to_status,at) VALUES(:i,'ack','acknowledged',:n)"), {"i": iid, "n": now})
        c.execute(text("UPDATE incidents SET status='investigating' WHERE id=:i AND status='open'"), {"i": iid})
    audit.log("acknowledged", "incident", iid, actor=actor)
    return {"incident_id": iid, "acknowledged": True}


def status(iid: int) -> dict:
    from .db import query_df, records

    hist = records(query_df("SELECT level, reason, at FROM escalations WHERE incident_id=:i ORDER BY at", {"i": iid}))
    notes = records(query_df("SELECT level, channel, recipient, subject, status, at FROM notifications WHERE incident_id=:i ORDER BY at DESC LIMIT 20", {"i": iid}))
    return {"level": max([h["level"] for h in hist], default=0), "acknowledged": is_acked(iid), "history": hist, "notifications": notes}
