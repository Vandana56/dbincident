import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analytics, audit, copilot, escalation, postmortem, rca, service
from .config import settings
from .db import query_df, records
from .monitoring import monitor

BASE = Path(__file__).parent
Path("reports").mkdir(exist_ok=True)

async def _loop(fn, every: int):
    await asyncio.sleep(5)
    while True:
        try:
            await asyncio.to_thread(fn)
        except Exception:
            logging.exception("background job %s failed", fn.__name__)
        await asyncio.sleep(every)


@asynccontextmanager
async def lifespan(_app):
    tasks = []
    if settings.monitor_enabled:
        tasks = [asyncio.create_task(_loop(monitor.run_cycle, settings.monitor_interval_sec)),
                 asyncio.create_task(_loop(escalation.run_cycle, settings.escalation_interval_sec))]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="DB Incident Assistant", version="3.0", lifespan=lifespan,
              description="Recommend-only: monitors, detects, triages, explains and escalates. Executes nothing on production.")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/reports", StaticFiles(directory="reports"), name="reports")


class IncidentIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=5000)
    environment: str = "production"
    affected_users: int = Field(0, ge=0)
    db_engine: str | None = None


class StatusIn(BaseModel):
    status: str = Field(pattern="^(open|investigating|mitigated|resolved)$")
    assignee_id: int | None = None
    resolution_notes: str | None = None


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(BASE / "static" / "index.html")


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/analyze")
def analyze(body: IncidentIn):
    """Dry run: full analysis, nothing stored."""
    return service.analyze(body.model_dump())


@app.post("/incidents")
def create_incident(body: IncidentIn, x_actor: str = Header("anonymous")):
    """Analyze and store (only if it is a database incident)."""
    return service.analyze(body.model_dump(), persist=True, actor=x_actor)


@app.get("/incidents")
def list_incidents(status: str | None = None, severity: str | None = None, q: str | None = None, limit: int = 100):
    return service.list_incidents(status, severity, q, limit)


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: int):
    inc = service.get_incident(incident_id)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


@app.patch("/incidents/{incident_id}/status")
def update_status(incident_id: int, body: StatusIn, x_actor: str = Header("anonymous")):
    if body.status == "resolved" and not body.resolution_notes:
        raise HTTPException(422, "resolution_notes required when resolving")
    try:
        return service.update_incident(incident_id, body.status, body.assignee_id, body.resolution_notes, x_actor)
    except KeyError:
        raise HTTPException(404, "incident not found")


@app.get("/engineers")
def engineers():
    return records(query_df("""SELECT e.id, e.name, e.team_id, t.name AS team, e.on_call
                               FROM engineers e LEFT JOIN teams t ON t.id=e.team_id ORDER BY t.name, e.name"""))


@app.get("/analytics/summary")
def summary():
    return analytics.summary()


@app.get("/analytics/workload")
def workload():
    return analytics.workload()


@app.get("/analytics/at-risk")
def at_risk():
    return service.open_incident_risk()


@app.get("/models/info")
def models_info():
    def load(name):
        p = Path("reports") / name
        return json.loads(p.read_text()) if p.exists() else None
    return {"breach": load("sla_breach_metrics.json"), "severity": load("severity_metrics.json"),
            "retrieval": load("retrieval_eval.json"),
            "breach_plot": "/reports/sla_breach_eval.png" if (Path("reports") / "sla_breach_eval.png").exists() else None}


# ---------- v3: monitoring, RCA, escalation, postmortem, copilot, audit -------------
class QuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    incident_id: int | None = None


class CorrectionIn(BaseModel):
    severity: str | None = None
    category: str | None = None


class SimIn(BaseModel):
    scenario: str = Field(pattern="^(connection_spike|blocking|replication_lag)$")


@app.get("/monitor/targets")
def monitor_targets():
    from .monitoring import collector
    return {"targets": list(collector.targets()) + ["demo"], "interval_sec": settings.monitor_interval_sec,
            "enabled": settings.monitor_enabled}


@app.get("/monitor/overview")
def monitor_overview(target: str = "local", minutes: int = 60):
    return monitor.overview(target, minutes)


@app.post("/monitor/collect")
def monitor_collect():
    return monitor.run_cycle()


@app.post("/monitor/simulate")
def monitor_simulate(body: SimIn):
    """Inject a clearly-labelled synthetic anomaly (target 'demo') to see detection -> RCA -> escalation end to end."""
    return monitor.simulate(body.scenario)


@app.delete("/monitor/simulated")
def monitor_reset_simulation():
    monitor.reset_simulation()
    return {"ok": True}


@app.get("/anomalies")
def anomalies(status: str | None = None, limit: int = 50):
    q = "SELECT id, target, metric, detected_at, last_seen, status, value, baseline, kind, reason, incident_id FROM anomalies"
    params: dict = {"n": min(limit, 200)}
    if status:
        q += " WHERE status=:s"; params["s"] = status
    return records(query_df(q + " ORDER BY id DESC LIMIT :n", params))


@app.get("/incidents/{incident_id}/rca")
def get_rca(incident_id: int):
    r = rca.get_latest(incident_id)
    if not r:
        raise HTTPException(404, "no RCA yet")
    return r


@app.post("/incidents/{incident_id}/rca")
def run_rca(incident_id: int):
    return rca.run_for_incident(incident_id)


@app.get("/incidents/{incident_id}/escalation")
def get_escalation(incident_id: int):
    return escalation.status(incident_id)


@app.post("/incidents/{incident_id}/ack")
def ack(incident_id: int, x_actor: str = Header("anonymous")):
    return escalation.acknowledge(incident_id, x_actor)


@app.patch("/incidents/{incident_id}/correction")
def correction(incident_id: int, body: CorrectionIn, x_actor: str = Header("anonymous")):
    try:
        return service.correct_incident(incident_id, body.severity, body.category, x_actor)
    except KeyError:
        raise HTTPException(404, "incident not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/incidents/{incident_id}/postmortem")
def make_postmortem(incident_id: int, x_actor: str = Header("anonymous")):
    try:
        return postmortem.generate(incident_id, x_actor)
    except KeyError:
        raise HTTPException(404, "incident not found")


@app.get("/incidents/{incident_id}/postmortem")
def read_postmortem(incident_id: int):
    r = postmortem.get(incident_id)
    if not r:
        raise HTTPException(404, "no postmortem yet")
    return r


@app.post("/copilot/ask")
def copilot_ask(body: QuestionIn, x_actor: str = Header("anonymous")):
    audit.log("copilot_question", "incident", body.incident_id, {"q": body.question[:200]}, actor=x_actor)
    return copilot.ask(body.question, body.incident_id)


@app.get("/audit")
def audit_log(limit: int = 100, entity: str | None = None):
    q, params = "SELECT id, at, actor, action, entity, entity_id, details FROM audit_log", {"n": min(limit, 500)}
    if entity:
        q += " WHERE entity=:e"; params["e"] = entity
    return records(query_df(q + " ORDER BY id DESC LIMIT :n", params))


@app.get("/notifications")
def notifications(limit: int = 50):
    return records(query_df("SELECT id, incident_id, level, channel, recipient, subject, status, at FROM notifications "
                            "ORDER BY id DESC LIMIT :n", {"n": min(limit, 200)}))
