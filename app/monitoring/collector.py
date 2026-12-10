"""Read-only PostgreSQL metric collector. Use a dedicated role with `GRANT pg_monitor` (never a superuser).
All sessions are opened READ ONLY. Counter metrics are converted to per-interval rates."""
import time
from functools import lru_cache

from sqlalchemy import create_engine, text

from ..config import settings

ACTIVITY_SQL = """
SELECT 100.0 * count(*) FILTER (WHERE backend_type = 'client backend') / current_setting('max_connections')::int AS connections_used_pct,
  count(*) FILTER (WHERE state = 'active' AND pid <> pg_backend_pid()) AS active_sessions,
  count(*) FILTER (WHERE state ~ '^idle in transaction') AS idle_in_tx_sessions,
  COALESCE(max(extract(epoch FROM now() - query_start)) FILTER (WHERE state = 'active' AND pid <> pg_backend_pid() AND backend_type = 'client backend'), 0) AS longest_query_sec,
  COALESCE(max(extract(epoch FROM now() - state_change)) FILTER (WHERE state ~ '^idle in transaction'), 0) AS longest_idle_in_tx_sec,
  count(*) FILTER (WHERE cardinality(pg_blocking_pids(pid)) > 0) AS blocked_sessions
FROM pg_stat_activity"""
DB_SQL = """SELECT xact_commit, xact_rollback, deadlocks, temp_files, blks_hit, blks_read, pg_database_size(datname) / 1e9 AS db_size_gb
FROM pg_stat_database WHERE datname = current_database()"""
REPL_SQL = """SELECT CASE WHEN pg_is_in_recovery() THEN extract(epoch FROM now() - pg_last_xact_replay_timestamp())
  ELSE (SELECT max(extract(epoch FROM replay_lag)) FROM pg_stat_replication) END"""

SESSIONS_SQL = """SELECT coalesce(nullif(application_name, ''), '(none)') AS app, state, count(*) AS n
FROM pg_stat_activity WHERE backend_type = 'client backend' GROUP BY 1, 2 ORDER BY n DESC LIMIT 15"""
LONGEST_SQL = """SELECT pid, usename, application_name, state, wait_event_type, wait_event,
  extract(epoch FROM now() - query_start)::int AS duration_sec, left(query, 300) AS query
FROM pg_stat_activity WHERE state = 'active' AND pid <> pg_backend_pid() AND backend_type = 'client backend'
ORDER BY query_start LIMIT 5"""
BLOCKING_SQL = """SELECT b.pid AS blocked_pid, left(b.query, 200) AS blocked_query, k.pid AS blocker_pid, k.state AS blocker_state,
  left(k.query, 200) AS blocker_query, extract(epoch FROM now() - k.xact_start)::int AS blocker_xact_age_sec,
  k.application_name AS blocker_app
FROM pg_stat_activity b JOIN LATERAL unnest(pg_blocking_pids(b.pid)) AS bp(pid) ON true
JOIN pg_stat_activity k ON k.pid = bp.pid LIMIT 20"""
STATEMENTS_SQL = """SELECT left(query, 200) AS query, calls, round(total_exec_time::numeric, 1) AS total_ms,
  round(mean_exec_time::numeric, 1) AS mean_ms FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 5"""

_last: dict[str, tuple[float, dict]] = {}


def targets() -> dict[str, str]:
    spec = settings.monitor_targets.strip()
    if not spec:
        return {"local": settings.database_url}
    out = {}
    for part in spec.split(";"):
        if "=" in part:
            name, url = part.split("=", 1)
            out[name.strip()] = url.strip()
    return out


@lru_cache(maxsize=16)
def _engine(url: str):
    return create_engine(url, pool_size=2, max_overflow=0, pool_pre_ping=True, connect_args={"connect_timeout": 5})


def _rows(c, sql):
    return [dict(r) for r in c.execute(text(sql)).mappings().all()]


def collect(name: str, url: str) -> dict[str, float]:
    with _engine(url).connect().execution_options(postgresql_readonly=True) as c:
        a = dict(c.execute(text(ACTIVITY_SQL)).mappings().one())
        d = dict(c.execute(text(DB_SQL)).mappings().one())
        lag = c.execute(text(REPL_SQL)).scalar()
    m = {k: float(v) for k, v in a.items() if v is not None}
    m["db_size_gb"] = float(d.pop("db_size_gb"))
    if lag is not None:
        m["replication_lag_sec"] = max(0.0, float(lag))
    now, counters = time.time(), {k: float(v or 0) for k, v in d.items()}
    prev, _last[name] = _last.get(name), (now, counters)
    if prev and now - prev[0] > 0:
        dt, delta = now - prev[0], {k: max(0.0, counters[k] - prev[1][k]) for k in counters}
        m["tps"] = (delta["xact_commit"] + delta["xact_rollback"]) / dt
        m["deadlocks_per_min"] = delta["deadlocks"] / dt * 60
        m["temp_files_per_min"] = delta["temp_files"] / dt * 60
        reads = delta["blks_hit"] + delta["blks_read"]
        if reads >= 100:
            m["cache_hit_pct"] = 100 * delta["blks_hit"] / reads
    return m


def snapshot_details(name: str, url: str) -> dict:
    """Point-in-time evidence for RCA. Query text may contain sensitive literals: see snapshot_include_query_text."""
    out: dict = {"captured_at": time.time()}
    with _engine(url).connect().execution_options(postgresql_readonly=True) as c:
        out["sessions_by_app"] = _rows(c, SESSIONS_SQL)
        out["longest_queries"] = _rows(c, LONGEST_SQL)
        out["blocking"] = _rows(c, BLOCKING_SQL)
    try:
        with _engine(url).connect().execution_options(postgresql_readonly=True) as c:
            out["top_statements"] = _rows(c, STATEMENTS_SQL)
    except Exception:
        out["top_statements"] = []   # pg_stat_statements not installed
    if not settings.snapshot_include_query_text:
        for k, fields in (("longest_queries", ("query",)), ("blocking", ("blocked_query", "blocker_query")),
                          ("top_statements", ("query",))):
            for row in out[k]:
                for f in fields:
                    row[f] = "[redacted]"
    return out
