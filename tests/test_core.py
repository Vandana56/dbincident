import pandas as pd

from app import sla
from app.classifier import classify
from app.ml.features import compute_features
from app.severity import predict_severity


def test_keyword_classification_without_embeddings():
    r = classify("Postgres deadlock detected, sessions blocked, lock timeout", use_embeddings=False)
    assert r["is_database"] and r["subtype"] == "deadlock" and r["engine"] == "postgresql"
    assert not classify("Printer on floor 3 is out of toner", use_embeddings=False)["is_database"]


def test_severity_and_sla():
    s = predict_severity("database down, cannot connect", "production", 2000, "availability")
    assert s["severity"] == "P1"
    now = pd.Timestamp.now(tz="UTC").to_pydatetime()
    assert sla.sla_state(now, sla.deadline(now, "P1"), now)["state"] == "on_track"


def test_no_future_leakage():
    t0 = pd.Timestamp("2026-01-01 10:00", tz="UTC")
    inc = pd.DataFrame([
        dict(id=1, category="slow_query", severity="P2", initial_assignee_id=1, team_id=1,
             created_at=t0, resolved_at=t0 + pd.Timedelta(hours=3), sla_deadline=t0 + pd.Timedelta(hours=4)),
        dict(id=2, category="slow_query", severity="P2", initial_assignee_id=1, team_id=1,
             created_at=t0 + pd.Timedelta(minutes=45), resolved_at=None, sla_deadline=t0 + pd.Timedelta(hours=9)),
    ])
    inc["resolved_at"] = pd.to_datetime(inc.resolved_at, utc=True)
    ev = pd.DataFrame([
        dict(incident_id=1, event_type="status_change", at=t0 + pd.Timedelta(minutes=10)),
        dict(incident_id=1, event_type="status_change", at=t0 + pd.Timedelta(minutes=90)),  # after T
    ])
    T = t0 + pd.Timedelta(minutes=30)
    f = compute_features(inc.iloc[0].to_dict(), T, inc, ev)
    assert f["status_changes"] == 1          # event at +90m is in the future
    assert f["assignee_workload"] == 0       # incident 2 is created after T
    assert f["hist_median_resolution_min"] == 240.0  # nothing resolved by T -> default, not own outcome


def test_severity_falls_back_to_rules_without_model():
    from app.severity import predict_severity
    r = predict_severity("minor slow query", "staging", 2, "slow_query")
    assert r["severity"] in ("P3", "P4") and r["source"] == "rules"


def test_retrieval_rank_metrics():
    from scripts.eval_retrieval import rank_metrics
    hit, prec, rr = rank_metrics([5, 9, 3, 1], {9, 1}, k=4)
    assert hit == 1.0 and prec == 0.5 and rr == 0.5
    assert rank_metrics([1, 2], {7}, k=2) == (0.0, 0.0, 0.0)


# ---------------- v3: anomaly detection, RCA, escalation, postmortem ----------------
def test_anomaly_detection_confirms_and_ignores_noise():
    import random
    from app.monitoring.anomaly import detect
    rnd = random.Random(1)
    calm = [rnd.gauss(35, 3) for _ in range(80)]
    assert detect({"connections_used_pct": calm}) == []                       # normal
    assert detect({"connections_used_pct": calm + [95.0]}) == []              # single spike not confirmed
    hit = detect({"connections_used_pct": calm + [93.0, 94.0]})
    assert hit and hit[0]["metric"] == "connections_used_pct" and hit[0]["kind"] == "threshold"
    # statistical-only detection (below fixed limit but far from baseline)
    stat = detect({"replication_lag_sec": [rnd.gauss(2, 1) for _ in range(80)] + [45.0, 50.0]})
    assert stat and stat[0]["kind"] == "statistical"
    # throughput collapse (down direction)
    assert detect({"tps": [rnd.gauss(120, 8) for _ in range(80)] + [4.0, 3.0]})


def test_rca_uses_evidence_and_guards_risky_actions():
    from app.rca import hypothesize
    details = {"blocking": [{"blocked_pid": 1, "blocker_pid": 9, "blocker_state": "idle in transaction",
                             "blocker_query": "SELECT 1 FOR UPDATE", "blocker_xact_age_sec": 900, "blocker_app": "batch"}],
               "sessions_by_app": [], "longest_queries": [], "top_statements": []}
    h = hypothesize({"blocked_sessions": 5, "longest_idle_in_tx_sec": 900}, {}, details)
    top = h[0]
    assert "transaction" in top["cause"].lower() and top["confidence"] >= 0.8
    assert any("Session 9" in e["detail"] for e in top["evidence"])
    risky = [a for a in top["actions"] if "terminate" in a["action"].lower()]
    assert risky and all(a["requires_approval"] and a["risk"] == "high" for a in risky)
    assert hypothesize({}, {}, {})[0]["confidence"] == 0.1                      # honest "no clear cause"


def test_escalation_policy():
    from app.escalation import desired_level
    assert max(desired_level("P1", 0, False, "on_track", 0.1)) == 2             # P1: lead immediately
    assert max(desired_level("P1", 20, False, "on_track", 0.1)) == 3            # unacked 20 min -> manager
    assert max(desired_level("P1", 20, True, "on_track", 0.1)) == 1             # ack stops time-based escalation (reached levels persist)
    assert max(desired_level("P4", 500, False, "on_track", 0.1)) == 1
    assert max(desired_level("P3", 0, True, "on_track", 0.85)) == 2             # high breach probability
    assert max(desired_level("P2", 0, True, "breached", None)) == 3


def test_postmortem_render_is_a_clearly_marked_draft():
    from datetime import datetime, timezone
    from app.postmortem import render
    t = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    f = {"id": 7, "title": "Too many connections", "severity": "P1", "category": "connection_exhaustion", "environment": "production",
         "affected_users": 1200, "detected_by": "monitoring", "created_at": t, "resolution_notes": "Fixed pool leak",
         "minutes": {"detect_to_incident": 0.5, "to_acknowledge": 4.0, "to_mitigate": 20.0, "to_resolve": 55.0},
         "sla_met": True, "sla_overrun_min": 0.0, "max_level": 2, "events": [], "escalations": [], "audit": [],
         "rca": [{"cause": "Pool leak", "confidence": 0.8, "evidence": [{"type": "session", "detail": "'checkout' holds 80%"}]}]}
    md = render(f)
    assert "DRAFT" in md and "Pool leak" in md and "Detected automatically" in md and "connection usage" in md.lower()


def test_safety_guard():
    from app.safety import guard
    s = guard([{"action": "Restart the instance"}, {"action": "Review dashboards", "risk": "low"}])
    assert s[0]["requires_approval"] and not s[1]["requires_approval"]
