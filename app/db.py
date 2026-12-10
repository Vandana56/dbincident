import pandas as pd
from sqlalchemy import create_engine, text

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
TIME_COLS = {"created_at", "resolved_at", "sla_deadline", "at", "ts", "detected_at", "last_seen", "cleared_at", "generated_at"}


def query_df(sql: str, params: dict | None = None) -> pd.DataFrame:
    with engine.connect() as c:
        df = pd.read_sql(text(sql), c, params=params or {})
    for col in df.columns:
        if col in TIME_COLS:
            df[col] = pd.to_datetime(df[col], utc=True)
    return df


def records(df: pd.DataFrame) -> list[dict]:
    """DataFrame -> JSON-safe list of dicts (timestamps ISO, NaN/NaT -> None, numpy -> python)."""
    out = []
    for r in df.to_dict("records"):
        clean = {}
        for k, v in r.items():
            if isinstance(v, pd.Timestamp):
                v = v.isoformat()
            elif isinstance(v, (list, tuple, str)) or v is None:
                pass
            elif pd.isna(v):
                v = None
            elif hasattr(v, "item"):
                v = v.item()
            clean[k] = v
        out.append(clean)
    return out
