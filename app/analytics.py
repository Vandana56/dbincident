"""Step 7: administrator analytics."""
from datetime import datetime, timezone

from .db import query_df, records


def summary() -> dict:
    inc = query_df("SELECT category, severity, created_at, resolved_at, sla_deadline FROM incidents WHERE source <> 'simulation'")
    if inc.empty:
        return {"total": 0}
    res = inc[inc.resolved_at.notna()].copy()
    res["mins"] = (res.resolved_at - res.created_at).dt.total_seconds() / 60
    res["breached"] = res.resolved_at > res.sla_deadline
    now = datetime.now(timezone.utc)
    open_ = inc[inc.resolved_at.isna()]
    return {
        "total": len(inc), "open": len(open_),
        "open_already_breached": int((open_.sla_deadline < now).sum()),
        "by_severity": inc.severity.value_counts().to_dict(),
        "by_category": inc.category.value_counts().to_dict(),
        "sla_breach_rate": round(float(res.breached.mean()), 3) if len(res) else None,
        "breach_rate_by_severity": res.groupby("severity").breached.mean().round(3).to_dict(),
        "mean_resolution_min_by_category": res.groupby("category").mins.mean().round(1).to_dict(),
        "median_resolution_min_by_severity": res.groupby("severity").mins.median().round(1).to_dict(),
    }


def workload() -> list[dict]:
    df = query_df("""SELECT e.id, e.name, t.name AS team, e.on_call,
                     count(i.id) FILTER (WHERE i.resolved_at IS NULL) AS open_incidents
                     FROM engineers e LEFT JOIN teams t ON t.id=e.team_id
                     LEFT JOIN incidents i ON i.initial_assignee_id=e.id
                     GROUP BY e.id, e.name, t.name, e.on_call ORDER BY open_incidents DESC""")
    return records(df)
