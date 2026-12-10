"""Point-in-time feature builder for SLA-breach prediction.

LEAKAGE RULES (every feature is computed 'as of' time T = prediction time):
  * status changes: only events with at <= T
  * workload: incidents created <= T and not resolved by T (resolved_at > T counts as still open)
  * historical duration: only incidents with resolved_at <= T
  * assignee: the assignee known at triage (initial_assignee_id), never the final one
  * label (resolved_at > sla_deadline) is never used as a feature
"""
import numpy as np
import pandas as pd

FEATURES = ["severity_rank", "log_affected_users", "is_prod", "status_changes", "assignee_workload",
            "team_workload", "hist_median_resolution_min", "hist_p90_resolution_min",
            "remaining_sla_min", "elapsed_min", "pressure_ratio", "hour_of_day", "is_weekend"]
SEV_RANK = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}
DEFAULT_RES_MIN = 240.0


def compute_features(row: dict, T, incidents: pd.DataFrame, events: pd.DataFrame) -> dict:
    T = pd.Timestamp(T)
    rid = row.get("id")
    created = pd.Timestamp(row["created_at"])

    # 1) status changes known at T
    changes = 0
    if rid is not None and not events.empty:
        e = events[(events.incident_id == rid) & (events.event_type == "status_change") & (events["at"] <= T)]
        changes = len(e)

    # 2) workload at T (excluding the incident itself)
    if incidents.empty:
        open_now = incidents
    else:
        open_now = incidents[(incidents.created_at <= T) &
                             (incidents.resolved_at.isna() | (incidents.resolved_at > T))]
        if rid is not None:
            open_now = open_now[open_now.id != rid]
    aw = np.nan
    if row.get("initial_assignee_id") is not None and not pd.isna(row.get("initial_assignee_id")):
        aw = float((open_now.initial_assignee_id == row["initial_assignee_id"]).sum()) if len(open_now) else 0.0
    tw = float((open_now.team_id == row.get("team_id")).sum()) if len(open_now) else 0.0

    # 3) historical resolution duration, only from incidents already resolved by T
    med = p90 = DEFAULT_RES_MIN
    if not incidents.empty:
        done = incidents[incidents.resolved_at.notna() & (incidents.resolved_at <= T)].copy()
        done["dur"] = (done.resolved_at - done.created_at).dt.total_seconds() / 60
        same = done[done.category == row.get("category")]
        pool = same if len(same) >= 5 else done
        if len(pool) >= 5:
            med, p90 = float(pool.dur.median()), float(pool.dur.quantile(0.9))

    remaining = (pd.Timestamp(row["sla_deadline"]) - T).total_seconds() / 60
    elapsed = (T - created).total_seconds() / 60
    return {
        "severity_rank": SEV_RANK[row["severity"]],
        "log_affected_users": float(np.log1p(row.get("affected_users", 0))),
        "is_prod": int(str(row.get("environment", "production")).lower() in ("prod", "production")),
        "status_changes": changes,
        "assignee_workload": aw,
        "team_workload": tw,
        "hist_median_resolution_min": med,
        "hist_p90_resolution_min": p90,
        "remaining_sla_min": remaining,
        "elapsed_min": elapsed,
        "pressure_ratio": med / max(remaining, 1.0),
        "hour_of_day": T.hour,
        "is_weekend": int(T.dayofweek >= 5),
    }


def build_training_frame(incidents: pd.DataFrame, events: pd.DataFrame, offset_min: int = 30) -> pd.DataFrame:
    """One snapshot per resolved incident at T = created_at + offset_min.
    Incidents already resolved before T are dropped (nothing left to predict)."""
    rows = []
    for _, r in incidents[incidents.resolved_at.notna()].iterrows():
        T = r.created_at + pd.Timedelta(minutes=offset_min)
        if r.resolved_at <= T:
            continue
        f = compute_features(r.to_dict(), T, incidents, events)
        f.update({"incident_id": r.id, "T": T, "label": int(r.resolved_at > r.sla_deadline)})
        rows.append(f)
    return pd.DataFrame(rows)
