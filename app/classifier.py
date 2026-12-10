"""Step 1: is this a database incident? Hybrid keyword + embedding-prototype score."""
import re

import numpy as np

from .config import settings

SUBTYPES = {
    "deadlock": ["deadlock", "lock wait", "blocked session", "lock timeout", "blocking chain", "idle in transaction", "long running transaction"],
    "connection_exhaustion": ["too many connections", "connection pool", "max_connections",
                              "remaining connection slots", "connection refused", "pgbouncer"],
    "slow_query": ["slow query", "query timeout", "long running query", "full table scan",
                   "missing index", "execution plan", "high cpu", "query latency"],
    "replication_lag": ["replication lag", "replica", "standby", "wal", "binlog", "out of sync"],
    "storage_full": ["disk full", "no space left", "tablespace", "transaction log full", "disk usage"],
    "backup_failure": ["backup failed", "backup job", "restore", "pg_dump", "snapshot", "point-in-time"],
    "corruption": ["corrupt", "checksum", "invalid page", "data inconsistency"],
    "availability": ["database down", "db down", "failover", "cannot connect", "crash",
                     "database unavailable", "instance unreachable"],
}
ENGINES = {
    "postgresql": ["postgres", "postgresql", "psql", "pgbouncer", "pg_"],
    "mysql": ["mysql", "mariadb", "innodb", "binlog"],
    "sqlserver": ["sql server", "mssql", "t-sql", "tempdb"],
    "oracle": ["oracle", "ora-", "tablespace"],
    "mongodb": ["mongodb", "mongo", "mongod"],
}
PROTOTYPES = {
    "deadlock": "Transactions are deadlocked and sessions are blocked waiting on locks in the database",
    "connection_exhaustion": "Application cannot get database connections, connection pool exhausted, too many connections",
    "slow_query": "Database queries are very slow, high CPU on the database server, missing index",
    "replication_lag": "Read replica is lagging behind the primary database, replication delay",
    "storage_full": "Database disk or transaction log is full, no space left on device",
    "backup_failure": "Scheduled database backup failed or restore is failing",
    "corruption": "Database corruption, invalid page or checksum errors, inconsistent data",
    "availability": "The database instance is down or unreachable, failover happened",
}


def keyword_scores(text: str) -> dict[str, int]:
    t = text.lower()
    return {k: sum(1 for w in words if w in t) for k, words in SUBTYPES.items()}


def detect_engine(text: str, hint: str | None = None) -> str | None:
    if hint:
        return hint.lower()
    t = text.lower()
    best = max(ENGINES, key=lambda e: sum(w in t for w in ENGINES[e]))
    return best if any(w in t for w in ENGINES[best]) else None


def _embedding_similarity(text: str) -> dict[str, float]:
    from .embeddings import get_embeddings

    emb = get_embeddings()
    q = np.array(emb.embed_query(text))
    protos = np.array(emb.embed_documents(list(PROTOTYPES.values())))
    sims = protos @ q  # normalised -> cosine
    return dict(zip(PROTOTYPES.keys(), sims.tolist()))


def classify(text: str, engine_hint: str | None = None, use_embeddings: bool = True) -> dict:
    kw = keyword_scores(text)
    sims = _embedding_similarity(text) if use_embeddings else {k: 0.0 for k in SUBTYPES}
    combined = {
        k: 0.6 * min(1.0, kw[k] / 2) + 0.4 * max(0.0, sims[k]) for k in SUBTYPES
    }
    subtype = max(combined, key=combined.get)
    confidence = round(combined[subtype], 3)
    return {
        "is_database": confidence >= settings.db_incident_threshold,
        "confidence": confidence,
        "subtype": subtype if confidence >= settings.db_incident_threshold else None,
        "engine": detect_engine(text, engine_hint),
        "keyword_hits": {k: v for k, v in kw.items() if v},
    }
