"""Step 3: recommend the support team (and engineers). Recommendation only."""
from .db import query_df


def recommend(subtype: str | None, engine: str | None) -> dict | None:
    keys = {k for k in (subtype, engine) if k}
    teams = query_df(
        """SELECT t.id, t.name, t.specialties,
           (SELECT count(*) FROM incidents i WHERE i.team_id=t.id AND i.resolved_at IS NULL) AS open_count
           FROM teams t"""
    )
    if teams.empty:
        return None
    teams["match"] = teams.specialties.apply(lambda s: len(keys & set(s or [])))
    teams["score"] = teams.match * 2 - 0.1 * teams.open_count
    team = teams.sort_values("score", ascending=False).iloc[0]

    engs = query_df(
        """SELECT e.id, e.name, e.skills, e.on_call,
           (SELECT count(*) FROM incidents i WHERE i.initial_assignee_id=e.id AND i.resolved_at IS NULL) AS open_count
           FROM engineers e WHERE e.team_id=:t""",
        {"t": int(team.id)},
    )
    engineers = []
    if not engs.empty:
        engs["match"] = engs.skills.apply(lambda s: len(keys & set(s or [])))
        engs["score"] = engs.match * 2 + engs.on_call.astype(int) * 1.5 - 0.5 * engs.open_count
        for _, e in engs.sort_values("score", ascending=False).head(3).iterrows():
            engineers.append({"id": int(e.id), "name": e["name"], "on_call": bool(e.on_call),
                              "open_incidents": int(e.open_count)})
    return {"team_id": int(team.id), "team": team["name"], "team_open_incidents": int(team.open_count),
            "engineers": engineers}
