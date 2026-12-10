"""Shared guard: anything potentially disruptive must be approved by a human. Nothing is executed by this app."""
import re

RISKY = re.compile(
    r"\b(drop|truncate|delete|kill|terminate|restart|failover|promote|reindex|vacuum full|alter|rollback|"
    r"restore|shutdown|reboot|pg_resetwal|resize|rebuild|pg_terminate_backend|pg_cancel_backend)\b", re.I)


def guard(steps: list[dict]) -> list[dict]:
    for s in steps:
        if RISKY.search(s.get("action", "")):
            s["risk"] = "high"
        if s.get("risk") not in ("low", "medium", "high"):
            s["risk"] = "medium"
        s["requires_approval"] = s["risk"] != "low"
    return steps
