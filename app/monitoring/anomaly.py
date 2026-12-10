"""Anomaly detection (pure functions, no DB): fixed safety limits + robust statistical baseline.
A metric is flagged only if the LAST `confirm` samples are all anomalous (filters one-sample noise)."""
import numpy as np

WATCHED = ("connections_used_pct", "blocked_sessions", "longest_idle_in_tx_sec", "replication_lag_sec",
           "deadlocks_per_min", "longest_query_sec", "cache_hit_pct", "tps")
THRESH = {  # metric: (operator, limit)
    "connections_used_pct": (">=", 85), "blocked_sessions": (">=", 3), "longest_idle_in_tx_sec": (">=", 300),
    "replication_lag_sec": (">=", 60), "deadlocks_per_min": (">", 0), "longest_query_sec": (">=", 300),
    "cache_hit_pct": ("<=", 90)}
DOWN = {"cache_hit_pct", "tps"}                       # these are bad when they FALL
MIN_ABS = {"connections_used_pct": 15, "blocked_sessions": 2, "longest_idle_in_tx_sec": 120, "replication_lag_sec": 20,
           "longest_query_sec": 60, "cache_hit_pct": 5, "tps": 5, "deadlocks_per_min": 0.5}
REL_DROP = {"tps": 0.3}                               # tps must fall below 30% of baseline


def robust_z(x: float, base) -> tuple[float, float]:
    base = np.asarray(base, float)
    med = float(np.median(base))
    mad = float(np.median(np.abs(base - med)))
    scale = max(1.4826 * mad, 0.05 * max(abs(med), 1.0))   # floor avoids huge z on flat series
    return (x - med) / scale, med


def check_value(metric: str, x: float, base, z: float = 5.0, min_base: int = 30) -> dict | None:
    reasons, kind, score, med = [], None, None, None
    thr = THRESH.get(metric)
    if thr:
        op, lim = thr
        if (op == ">=" and x >= lim) or (op == "<=" and x <= lim) or (op == ">" and x > lim):
            reasons.append(f"{metric}={x:.1f} crosses fixed limit {op}{lim}")
            kind = "threshold"
    if len(base) >= min_base:
        score, med = robust_z(x, base)
        bad = score <= -z if metric in DOWN else score >= z
        if metric in REL_DROP:
            bad = bad and med >= 5 and x <= REL_DROP[metric] * med
        if bad and abs(x - med) >= MIN_ABS.get(metric, 1.0):
            reasons.append(f"deviates from baseline (median {med:.1f}, robust z={score:.1f})")
            kind = kind or "statistical"
    if not reasons:
        return None
    return {"metric": metric, "value": float(x), "baseline": med, "score": score, "kind": kind,
            "reason": "; ".join(reasons)}


def detect(series: dict[str, list[float]], z: float = 5.0, window: int = 120, confirm: int = 2,
           min_base: int = 30) -> list[dict]:
    found = []
    for metric in WATCHED:
        vals = series.get(metric)
        if not vals or len(vals) <= confirm:
            continue
        base = vals[:-confirm][-window:]
        results = [check_value(metric, v, base, z, min_base) for v in vals[-confirm:]]
        if all(results):
            found.append(results[-1])
    return found
