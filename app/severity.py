"""Step 2: severity (P1 highest). Trained XGBoost model when available, explainable rules as fallback/baseline."""

CRITICAL = ["outage", "down", "data loss", "corrupt", "cannot connect", "all users", "unavailable", "crash"]
HIGH = ["degraded", "timeout", "replication lag", "failover", "blocked", "exhausted", "disk full"]


def rule_severity(text: str, environment: str, affected_users: int, subtype: str | None) -> dict:
    t, score, reasons = text.lower(), 0, []
    env = environment.lower()
    if env in ("prod", "production"):
        score += 3; reasons.append("production environment")
    elif env in ("staging", "uat"):
        score += 1
    if any(w in t for w in CRITICAL):
        score += 3; reasons.append("critical wording (outage/down/corruption)")
    elif any(w in t for w in HIGH):
        score += 2; reasons.append("degradation wording")
    if affected_users >= 1000:
        score += 3; reasons.append(f"{affected_users} users affected")
    elif affected_users >= 100:
        score += 2; reasons.append(f"{affected_users} users affected")
    elif affected_users >= 10:
        score += 1
    if subtype in ("corruption", "availability"):
        score += 2; reasons.append(f"high-impact category: {subtype}")
    sev = "P1" if score >= 8 else "P2" if score >= 5 else "P3" if score >= 3 else "P4"
    return {"severity": sev, "score": score, "reasons": reasons}


def predict_severity(text: str, environment: str, affected_users: int, subtype: str | None) -> dict:
    rule = rule_severity(text, environment, affected_users, subtype)
    from .ml import severity_model

    m = severity_model.predict(text, subtype, environment, affected_users)
    if m is None:
        return {**rule, "source": "rules"}
    return {"severity": m["severity"], "probabilities": m["probabilities"], "source": "xgboost",
            "rule_baseline": rule["severity"], "reasons": rule["reasons"], "score": rule["score"]}
