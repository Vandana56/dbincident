"""Orchestrates: collect -> store -> detect -> (new anomaly) incident + RCA + escalation. Recommend-only."""
import json
import logging
import random
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import text

from .. import audit
from ..config import settings
from ..db import engine, query_df, records
from . import anomaly, collector

log = logging.getLogger(__name__)
_cycles = 0

TEMPLATES = {
    "connections_used_pct": ("Connection usage at {v:.0f}% of max_connections on {t}",
        "Connections are at {v:.0f}% of max_connections (baseline about {b}). Too many connections: the connection pool may be exhausted and new sessions can be refused.", "connection_exhaustion"),
    "blocked_sessions": ("{v:.0f} sessions blocked by locks on {t}",
        "{v:.0f} blocked sessions are waiting on locks (lock wait). A blocking transaction may be holding locks; deadlock or lock timeout errors are possible.", "deadlock"),
    "longest_idle_in_tx_sec": ("Transaction idle for {m:.0f} min on {t}",
        "A session has been idle in transaction for {m:.0f} minutes, a long running transaction that can hold locks, block other sessions and delay vacuum.", "deadlock"),
    "replication_lag_sec": ("Replication lag {v:.0f}s on {t}",
        "Replication lag is {v:.0f} seconds (baseline {b}). The replica or standby is falling behind the primary.", "replication_lag"),
    "deadlocks_per_min": ("Deadlocks detected on {t}",
        "{v:.1f} deadlocks per minute detected in database statistics; transactions are being rolled back.", "deadlock"),
    "longest_query_sec": ("Long running query ({m:.0f} min) on {t}",
        "A query has been running for {m:.0f} minutes. Slow query with possible high cpu and a bad execution plan.", "slow_query"),
    "cache_hit_pct": ("Cache hit ratio dropped to {v:.0f}% on {t}",
        "Buffer cache hit ratio fell to {v:.0f}% (baseline {b}); slow query and full table scan activity is likely.", "slow_query"),
    "tps": ("Transaction throughput collapsed on {t}",
        "Transactions per second dropped to {v:.1f} from about {b}. Database unavailable or the application cannot reach it; possible outage.", "availability"),
}


def incident_payload(metric: str, value: float, baseline, target: str, simulated: bool = False) -> dict:
    title, desc, cat = TEMPLATES[metric]
    b = "n/a" if baseline is None else f"{baseline:.0f}"
    kw = {"v": value, "b": b, "m": value / 60, "t": target}
    prefix = "[SIMULATED] " if simulated else "[Auto-detected] "
    return {"title": prefix + title.format(**kw), "description": desc.format(**kw), "category_hint": cat,
            "environment": settings.monitor_environment, "affected_users": 0, "db_engine": "postgresql"}


# ---------- storage -------------------------------------------------------
def store_samples(target: str, metrics: dict, ts=None):
    ts = ts or datetime.now(timezone.utc)
    with engine.begin() as c:
        c.execute(text("INSERT INTO metric_samples(ts,target,metric,value) VALUES(:ts,:t,:m,:v)"),
                  [{"ts": ts, "t": target, "m": k, "v": float(v)} for k, v in metrics.items()])


def series_frame(target: str, minutes: int = 360):
    return query_df("SELECT ts, metric, value FROM metric_samples WHERE target=:t "
                    "AND ts > now() - make_interval(mins => :m) ORDER BY ts", {"t": target, "m": minutes})


def overview(target: str, minutes: int = 60) -> dict:
    df = series_frame(target, 360)
    out = {}
    if df.empty:
        return out
    cutoff = df.ts.max() - timedelta(minutes=minutes)
    for metric, g in df.groupby("metric"):
        vals = g.value.tolist()
        base = vals[:-2][-settings.baseline_window:]
        out[metric] = {"latest": vals[-1], "baseline": float(np.median(base)) if len(base) >= 5 else None,
                       "ts": g.ts.iloc[-1].isoformat(), "series": [round(x, 3) for x in g[g.ts >= cutoff].value]}
    return out


def latest_and_baseline(target: str) -> tuple[dict, dict]:
    ov = overview(target, 60)
    return {m: o["latest"] for m, o in ov.items()}, {m: o["baseline"] for m, o in ov.items()}


# ---------- detection -----------------------------------------------------
def detect_target(target: str, details: dict | None = None, simulated: bool = False) -> list[int]:
    df = series_frame(target)
    series = {m: g.value.tolist() for m, g in df.groupby("metric")} if not df.empty else {}
    flagged = anomaly.detect(series, z=settings.anomaly_z, window=settings.baseline_window)
    open_ = query_df("SELECT id, metric FROM anomalies WHERE target=:t AND status='open'", {"t": target})
    open_by_metric = dict(zip(open_.metric, open_.id))
    new_ids, snap = [], details
    for f in flagged:
        if f["metric"] in open_by_metric:
            with engine.begin() as c:
                c.execute(text("UPDATE anomalies SET last_seen=now(), value=:v WHERE id=:i"),
                          {"v": f["value"], "i": int(open_by_metric[f["metric"]])})
            continue
        if snap is None:
            try:
                snap = collector.snapshot_details(target, collector.targets()[target])
            except Exception:
                log.exception("snapshot failed"); snap = {}
        with engine.begin() as c:
            aid = c.execute(text("""INSERT INTO anomalies(target,metric,value,baseline,score,kind,reason,evidence)
                VALUES(:t,:m,:v,:b,:s,:k,:r,CAST(:e AS jsonb)) RETURNING id"""),
                {"t": target, "m": f["metric"], "v": f["value"], "b": f["baseline"], "s": f["score"], "k": f["kind"],
                 "r": f["reason"], "e": json.dumps(snap, default=str)}).scalar_one()
        audit.log("anomaly_detected", "anomaly", aid, {"target": target, **f}, actor="monitor")
        new_ids.append(int(aid))
    names = {f["metric"] for f in flagged}
    for metric, aid in open_by_metric.items():
        if metric not in names:
            with engine.begin() as c:
                n = c.execute(text("UPDATE anomalies SET status='cleared', cleared_at=now() WHERE id=:i "
                                   "AND last_seen < now() - make_interval(secs => :s)"),
                              {"i": int(aid), "s": 3 * settings.monitor_interval_sec}).rowcount
            if n:
                audit.log("anomaly_cleared", "anomaly", aid, actor="monitor")
    for aid in new_ids:
        handle_new_anomaly(aid, simulated)
    return new_ids


def handle_new_anomaly(aid: int, simulated: bool = False):
    from .. import escalation, rca, service

    a = query_df("SELECT id, target, metric, value, baseline FROM anomalies WHERE id=:i", {"i": aid}).iloc[0]
    iid = None
    try:
        payload = incident_payload(a.metric, float(a.value), None if a.baseline != a.baseline else float(a.baseline),
                                   a.target, simulated)
        res = service.analyze(payload, persist=True, source="simulation" if simulated else "monitoring", actor="monitor")
        iid = res.get("incident_id")
        if iid:
            with engine.begin() as c:
                c.execute(text("UPDATE anomalies SET incident_id=:i WHERE id=:a"), {"i": iid, "a": aid})
    except Exception:
        log.exception("incident creation failed for anomaly %s", aid)
    try:
        rca.run_for_anomaly(aid)
    except Exception:
        log.exception("RCA failed for anomaly %s", aid)
    if iid:
        try:
            escalation.evaluate(iid)
        except Exception:
            log.exception("escalation failed for incident %s", iid)


def run_cycle() -> dict:
    global _cycles
    _cycles += 1
    found = {}
    for name, url in collector.targets().items():
        try:
            store_samples(name, collector.collect(name, url))
            found[name] = detect_target(name)
        except Exception as e:
            log.warning("monitor target %s failed: %s", name, e)
            found[name] = f"error: {type(e).__name__}"
    if _cycles % 120 == 1:
        with engine.begin() as c:
            c.execute(text("DELETE FROM metric_samples WHERE ts < now() - make_interval(days => :d)"),
                      {"d": settings.retention_days})
    return found


# ---------- demo / simulation (clearly labelled, target = "demo") -----------
BASE = {"connections_used_pct": (35, 3), "blocked_sessions": (0, 0.2), "longest_idle_in_tx_sec": (5, 3),
        "replication_lag_sec": (2, 1), "deadlocks_per_min": (0, 0), "longest_query_sec": (8, 4),
        "cache_hit_pct": (99, 0.3), "tps": (120, 10), "idle_in_tx_sessions": (1, 1), "active_sessions": (6, 2)}
SCENARIOS = {
    "connection_spike": {"bad": {"connections_used_pct": 93, "idle_in_tx_sessions": 18, "active_sessions": 9},
        "details": {"sessions_by_app": [{"app": "checkout-service", "state": "idle", "n": 120},
                                        {"app": "checkout-service", "state": "idle in transaction", "n": 18},
                                        {"app": "reporting", "state": "active", "n": 9}, {"app": "(none)", "state": "idle", "n": 4}],
                    "longest_queries": [], "blocking": [], "top_statements": []}},
    "blocking": {"bad": {"blocked_sessions": 6, "longest_idle_in_tx_sec": 1260, "idle_in_tx_sessions": 3},
        "details": {"sessions_by_app": [{"app": "orders-api", "state": "active", "n": 14}, {"app": "batch-importer", "state": "idle in transaction", "n": 1}],
                    "longest_queries": [{"pid": 4121, "usename": "app", "application_name": "orders-api", "state": "active", "wait_event_type": "Lock",
                                         "wait_event": "transactionid", "duration_sec": 840, "query": "UPDATE orders SET status = 'paid' WHERE id = $1"}],
                    "blocking": [{"blocked_pid": 4121 + i, "blocked_query": "UPDATE orders SET status = 'paid' WHERE id = $1", "blocker_pid": 3990,
                                  "blocker_state": "idle in transaction", "blocker_query": "SELECT * FROM orders WHERE id = 77 FOR UPDATE",
                                  "blocker_xact_age_sec": 1260, "blocker_app": "batch-importer"} for i in range(3)],
                    "top_statements": []}},
    "replication_lag": {"bad": {"replication_lag_sec": 240, "longest_query_sec": 2400, "tps": 260},
        "details": {"sessions_by_app": [{"app": "etl", "state": "active", "n": 3}], "blocking": [],
                    "longest_queries": [{"pid": 5100, "usename": "etl", "application_name": "etl", "state": "active", "wait_event_type": "IO",
                                         "wait_event": "DataFileRead", "duration_sec": 2400, "query": "INSERT INTO fact_sales SELECT * FROM staging_sales"}],
                    "top_statements": [{"query": "INSERT INTO fact_sales SELECT * FROM staging_sales", "calls": 1, "total_ms": 2400000, "mean_ms": 2400000}]}},
}


def simulate(scenario: str) -> dict:
    sc = SCENARIOS[scenario]
    rnd, now = random.Random(), datetime.now(timezone.utc)
    reset_demo_metrics()
    step = timedelta(seconds=settings.monitor_interval_sec)
    n_base = 60
    for i in range(n_base):
        store_samples("demo", {m: max(0.0, rnd.gauss(mu, sd)) for m, (mu, sd) in BASE.items()},
                      now - step * (n_base + 2 - i))
    for j in (2, 1):  # two consecutive bad samples = confirmed
        store_samples("demo", {**{m: max(0.0, rnd.gauss(mu, sd)) for m, (mu, sd) in BASE.items()}, **sc["bad"]}, now - step * (j - 1))
    details = {**sc["details"], "simulated": True}
    ids = detect_target("demo", details=details, simulated=True)
    audit.log("simulation_run", "monitor", "demo", {"scenario": scenario, "anomalies": ids})
    return {"scenario": scenario, "anomaly_ids": ids}


def reset_demo_metrics():
    with engine.begin() as c:
        c.execute(text("DELETE FROM metric_samples WHERE target='demo'"))
        c.execute(text("UPDATE anomalies SET status='cleared', cleared_at=now() WHERE target='demo' AND status='open'"))


def reset_simulation():
    reset_demo_metrics()
    with engine.begin() as c:
        c.execute(text("DELETE FROM incidents WHERE source='simulation'"))
        c.execute(text("DELETE FROM anomalies WHERE target='demo'"))
    audit.log("simulation_reset", "monitor", "demo")
