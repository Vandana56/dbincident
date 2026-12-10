"""Step 6: SLA tracking. Resolution targets in minutes (calendar time; adapt for business hours)."""
from datetime import datetime, timedelta, timezone

POLICY_MIN = {"P1": 60, "P2": 240, "P3": 480, "P4": 1440}


def deadline(created_at: datetime, severity: str) -> datetime:
    return created_at + timedelta(minutes=POLICY_MIN[severity])


def remaining_minutes(sla_deadline: datetime, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    return (sla_deadline - now).total_seconds() / 60


def sla_state(created_at, sla_deadline, now=None, breach_prob: float | None = None) -> dict:
    total = (sla_deadline - created_at).total_seconds() / 60
    rem = remaining_minutes(sla_deadline, now)
    if rem <= 0:
        state = "breached"
    elif rem < 0.25 * total or (breach_prob or 0) >= 0.7:
        state = "at_risk"
    else:
        state = "on_track"
    return {"deadline": sla_deadline.isoformat(), "remaining_minutes": round(rem, 1), "state": state}
