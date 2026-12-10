"""Evidence-based root-cause analysis. Every hypothesis lists the concrete evidence behind it and READ-ONLY next checks;
suggested actions are risk-labelled and need human approval when disruptive. Nothing is executed."""
import json
import logging
from collections import Counter, defaultdict

from .safety import guard

log = logging.getLogger(__name__)
LIMITATION = ("No deployment/change-event feed is connected, so recent releases or config changes cannot be correlated. "
              "Confidence is a heuristic score from the evidence found, not a probability.")


def _ev(kind, detail):
    return {"type": kind, "detail": detail}


def _fmt(x, nd=0):
    return "n/a" if x is None else f"{x:.{nd}f}"


def _conf(base, *bonuses):
    return round(min(0.95, base + sum(b for ok, b in bonuses if ok)), 2)


def hypothesize(latest: dict, baseline: dict, details: dict | None) -> list[dict]:
    d = details or {}
    sess, blocking = d.get("sessions_by_app") or [], d.get("blocking") or []
    longq, stmts = d.get("longest_queries") or [], d.get("top_statements") or []
    g, bl, out = latest.get, baseline.get, []

    cp = g("connections_used_pct")
    if cp is not None and cp >= 70:
        by_app, idle, itx, total = defaultdict(int), 0, 0, 0
        for s in sess:
            n = int(s["n"]); total += n; by_app[s["app"]] += n
            idle += n if s["state"] == "idle" else 0
            itx += n if str(s["state"]).startswith("idle in transaction") else 0
        ev = [_ev("metric", f"Connections at {cp:.0f}% of max_connections (baseline {_fmt(bl('connections_used_pct'))}%)")]
        share, top = 0.0, None
        if total:
            top = max(by_app, key=by_app.get); share = by_app[top] / total
            ev.append(_ev("session", f"'{top}' holds {by_app[top]} of {total} sessions ({share:.0%})"))
            if idle / total >= 0.6:
                ev.append(_ev("session", f"{idle / total:.0%} of sessions are idle (pool holding unused connections)"))
        if itx >= 5:
            ev.append(_ev("session", f"{itx} sessions are 'idle in transaction' (possible leak / missing commit)"))
        out.append({"cause": "Connection pool exhaustion or leak" + (f" in '{top}'" if share >= 0.5 else ""),
                    "confidence": _conf(0.4, (share >= 0.5, 0.2), (total and idle / total >= 0.6, 0.15), (itx >= 5, 0.1), (cp >= 90, 0.1)),
                    "evidence": ev,
                    "next_checks": ["Compare the app's configured pool size x instance count against max_connections",
                                    "Check recent deploys/scale-outs of the top connection-holding application",
                                    "Look for sessions idle in transaction (missing commit/rollback in code)"],
                    "actions": [{"action": "Lower the application pool size or add a pooler (e.g. PgBouncer) after review", "risk": "medium"},
                                {"action": "Terminate idle-in-transaction sessions older than 10 minutes", "risk": "high"}]})

    bs, ii = g("blocked_sessions") or 0, g("longest_idle_in_tx_sec") or 0
    if bs >= 1 or ii >= 120 or blocking:
        ev, top = [], None
        if bs:
            ev.append(_ev("metric", f"{bs:.0f} sessions currently blocked"))
        if ii >= 120:
            ev.append(_ev("metric", f"Longest idle-in-transaction session: {ii / 60:.0f} min"))
        if blocking:
            pid, n = Counter(b["blocker_pid"] for b in blocking).most_common(1)[0]
            top = next(b for b in blocking if b["blocker_pid"] == pid)
            ev.append(_ev("lock", f"Session {pid} ({top.get('blocker_app') or 'unknown app'}) blocks {n} session(s); "
                                  f"state={top['blocker_state']}, transaction open {top['blocker_xact_age_sec']}s"))
            ev.append(_ev("query", f"Blocker's last statement: {top.get('blocker_query')}"))
        idle_blocker = bool(top) and str(top["blocker_state"]).startswith("idle in transaction")
        out.append({"cause": "Long-running or forgotten transaction holding locks" if idle_blocker or ii >= 300 else "Lock contention between concurrent transactions",
                    "confidence": _conf(0.35, (bool(top), 0.25), (idle_blocker, 0.2), (bs >= 3, 0.1), (ii >= 300, 0.1)),
                    "evidence": ev,
                    "next_checks": ["Inspect the blocker session (pg_stat_activity) and the code path that opened the transaction",
                                    "Check whether a batch job or migration started around the anomaly time"],
                    "actions": [{"action": "Ask the owner of the blocking session to commit/rollback", "risk": "low"},
                                {"action": "Cancel or terminate the blocking session with pg_cancel_backend / pg_terminate_backend", "risk": "high"}]})

    lq, ch = g("longest_query_sec") or 0, g("cache_hit_pct")
    if lq >= 60 or (ch is not None and ch <= 92):
        ev = []
        if lq >= 60:
            ev.append(_ev("metric", f"Longest active query running {lq / 60:.1f} min"))
        if ch is not None and ch <= 92:
            ev.append(_ev("metric", f"Cache hit ratio {ch:.1f}% (baseline {_fmt(bl('cache_hit_pct'), 1)}%)"))
        if longq:
            q = longq[0]
            ev.append(_ev("query", f"Longest query: {q['duration_sec']}s by {q.get('usename')}/{q.get('application_name')}, "
                                   f"wait={q.get('wait_event_type')}/{q.get('wait_event')}: {q['query']}"))
        if stmts:
            ev.append(_ev("query", f"Top statement by total time: {stmts[0]['query']} ({stmts[0]['total_ms']} ms total)"))
        out.append({"cause": "Expensive or inefficient query (plan regression, missing index, or large scan)",
                    "confidence": _conf(0.35, (lq >= 300, 0.2), (ch is not None and ch <= 90, 0.15), (bool(longq), 0.15), (bool(stmts), 0.05)),
                    "evidence": ev,
                    "next_checks": ["Run EXPLAIN (not ANALYZE on prod) for the longest query and compare with its usual plan",
                                    "Check table/index statistics freshness (last autovacuum/analyze)"],
                    "actions": [{"action": "Review an index or query rewrite for the offending statement", "risk": "medium"},
                                {"action": "Terminate the runaway query if it is confirmed non-critical", "risk": "high"}]})

    lag = g("replication_lag_sec")
    if lag is not None and lag >= 30:
        ev = [_ev("metric", f"Replication lag {lag:.0f}s (baseline {_fmt(bl('replication_lag_sec'))}s)")]
        burst = bool(g("tps") and bl("tps") and g("tps") > 1.5 * bl("tps"))
        longtx = lq >= 300 or ii >= 300
        if burst:
            ev.append(_ev("metric", f"Throughput {g('tps'):.0f} tps vs baseline {bl('tps'):.0f} (write burst)"))
        if longtx:
            ev.append(_ev("metric", "Long-running query/transaction present (can delay replay or cause recovery conflicts)"))
        if longq:
            ev.append(_ev("query", f"Long statement: {longq[0]['query']}"))
        out.append({"cause": "Replica cannot keep up (write burst or long transaction)",
                    "confidence": _conf(0.4, (burst, 0.2), (longtx, 0.15), (bool(longq), 0.1), (lag >= 120, 0.1)),
                    "evidence": ev,
                    "next_checks": ["Check replica I/O and CPU saturation and network between primary and replica",
                                    "Compare WAL generation rate with replay rate (pg_stat_replication)"],
                    "actions": [{"action": "Pause or throttle the bulk write job after review", "risk": "medium"}]})

    dl = g("deadlocks_per_min") or 0
    if dl > 0:
        out.append({"cause": "Inconsistent lock ordering between concurrent transactions (deadlocks)",
                    "confidence": _conf(0.55, (bool(blocking), 0.15), (dl >= 1, 0.1)),
                    "evidence": [_ev("metric", f"{dl:.1f} deadlocks/min reported by pg_stat_database")],
                    "next_checks": ["Search the PostgreSQL log for 'deadlock detected' to see the statements involved"],
                    "actions": [{"action": "Make the involved code paths acquire locks in a consistent order", "risk": "medium"}]})

    tps, tb = g("tps"), bl("tps")
    if tps is not None and tb and tb >= 5 and tps <= 0.3 * tb:
        out.append({"cause": "Clients are not reaching the database (upstream outage, network issue, or database restart)",
                    "confidence": _conf(0.45, (cp is not None and cp < 50, 0.15), (bs == 0, 0.05)),
                    "evidence": [_ev("metric", f"Throughput {tps:.1f} tps vs baseline {tb:.0f} tps"),
                                 _ev("metric", f"Connections at {_fmt(cp)}% (low connection count suggests clients are absent)")],
                    "next_checks": ["Check application health/logs and load balancer", "Check for a recent database restart or failover"],
                    "actions": [{"action": "Verify network path and application health before touching the database", "risk": "low"}]})

    if not out:
        out.append({"cause": "No clear cause found in the collected evidence", "confidence": 0.1, "evidence": [],
                    "next_checks": ["Collect a fresh diagnostic snapshot", "Review PostgreSQL logs around the incident start"], "actions": []})
    for h in out:
        guard(h["actions"])
    return sorted(out, key=lambda h: -h["confidence"])[:4]


def _narrate(title: str, hyps: list[dict]) -> str:
    from . import llm

    facts = json.dumps([{k: h[k] for k in ("cause", "confidence", "evidence")} for h in hyps], default=str)
    txt = llm.generate("You are a senior database reliability engineer. Using ONLY the evidence below, write a 3-5 sentence "
                       "root-cause summary for the on-call engineer. State uncertainty. Do not invent facts or claim any action "
                       f"was taken.\nIncident: {title}\nHypotheses JSON: {facts}")
    if txt:
        return txt.strip()
    top = hyps[0]
    return (f"Most likely cause: {top['cause']} (confidence {top['confidence']:.0%}). "
            + " ".join(e["detail"] + "." for e in top["evidence"][:3]))


def _store(incident_id, anomaly_id, hyps, details, narrative) -> dict:
    from sqlalchemy import text
    from . import audit
    from .db import engine

    with engine.begin() as c:
        rid = c.execute(text("""INSERT INTO rca_reports(incident_id,anomaly_id,hypotheses,evidence,narrative)
            VALUES(:i,:a,CAST(:h AS jsonb),CAST(:e AS jsonb),:n) RETURNING id"""),
            {"i": incident_id, "a": anomaly_id, "h": json.dumps(hyps), "e": json.dumps(details or {}, default=str),
             "n": narrative}).scalar_one()
    audit.log("rca_generated", "incident", incident_id, {"report": rid, "top": hyps[0]["cause"]}, actor="rca")
    return {"id": rid, "hypotheses": hyps, "narrative": narrative, "limitations": LIMITATION}


def run_for_anomaly(anomaly_id: int) -> dict:
    from .db import query_df
    from .monitoring import monitor

    a = query_df("SELECT target, incident_id, evidence FROM anomalies WHERE id=:i", {"i": anomaly_id}).iloc[0]
    latest, base = monitor.latest_and_baseline(a.target)
    details = a.evidence if isinstance(a.evidence, dict) else json.loads(a.evidence or "{}")
    hyps = hypothesize(latest, base, details)
    title = query_df("SELECT title FROM incidents WHERE id=:i", {"i": int(a.incident_id)}).title.iloc[0] if a.incident_id == a.incident_id and a.incident_id else "anomaly"
    return _store(None if a.incident_id != a.incident_id else int(a.incident_id), anomaly_id, hyps, details, _narrate(title, hyps))


def run_for_incident(incident_id: int) -> dict:
    """Re-run RCA for an incident using the freshest metrics and a live snapshot (or the stored anomaly evidence)."""
    from .db import query_df
    from .monitoring import collector, monitor

    a = query_df("SELECT id, target, evidence FROM anomalies WHERE incident_id=:i ORDER BY id DESC LIMIT 1", {"i": incident_id})
    title = query_df("SELECT title FROM incidents WHERE id=:i", {"i": incident_id}).title.iloc[0]
    if not a.empty:
        target, aid = a.target.iloc[0], int(a.id.iloc[0])
        details = a.evidence.iloc[0]
        details = details if isinstance(details, dict) else json.loads(details or "{}")
    else:
        target, aid, details = next(iter(collector.targets())), None, {}
        try:
            details = collector.snapshot_details(target, collector.targets()[target])
        except Exception:
            log.warning("live snapshot unavailable for RCA")
    latest, base = monitor.latest_and_baseline(target)
    hyps = hypothesize(latest, base, details)
    return _store(incident_id, aid, hyps, details, _narrate(title, hyps))


def get_latest(incident_id: int) -> dict | None:
    from .db import query_df, records

    df = query_df("SELECT id, created_at, hypotheses, narrative FROM rca_reports WHERE incident_id=:i "
                  "ORDER BY id DESC LIMIT 1", {"i": incident_id})
    if df.empty:
        return None
    r = records(df)[0]
    r["limitations"] = LIMITATION
    return r
