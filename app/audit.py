import json
import logging

from sqlalchemy import text

from .db import engine


def log(action: str, entity: str | None = None, entity_id=None, details: dict | None = None, actor: str = "system"):
    """Append-only audit trail. Never raises into the caller."""
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO audit_log(actor,action,entity,entity_id,details) "
                           "VALUES(:a,:ac,:e,:i,CAST(:d AS jsonb))"),
                      {"a": actor, "ac": action, "e": entity, "i": None if entity_id is None else str(entity_id),
                       "d": json.dumps(details or {}, default=str)})
    except Exception:
        logging.getLogger(__name__).exception("audit write failed")
