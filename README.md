# DB Incident Assistant (v3: proactive, evidence-based)

A web app + API that triages **database incidents**. It is **recommend-only**: nothing is ever executed on
production. Resolution steps carry a risk level and anything not `low` (or containing DROP, restart, failover,
restore, kill …) is marked **needs human approval**.

## Run it
```bash
cp .env.example .env                    # add GEMINI_API_KEY (optional: falls back to historical notes)
docker compose up -d --build            # Postgres+pgvector and the web app
docker compose exec app python -m scripts.seed_data        # demo data + vector index (downloads embedding model once)
docker compose exec app python -m app.ml.train             # SLA-breach model + reports
docker compose exec app python -m app.ml.severity_model    # severity model
docker compose exec app python -m scripts.eval_retrieval --models sentence-transformers/all-MiniLM-L6-v2,sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 --chunk-sizes 200,800
```
Open **http://localhost:8000** (API docs at `/docs`). Without Docker: start Postgres with `docker compose up -d db`,
`pip install -r requirements.txt`, run the same commands without `docker compose exec app`, then
`uvicorn app.main:app --reload`.

## The website
* **Dashboard** – open/breached counts, historical breach rate, open incidents ranked by predicted breach risk with live
  countdowns, charts by severity/category, resolution time and engineer workload.
* **New incident** – describe a problem (or click an example) → detection, severity (with probabilities), SLA countdown,
  breach probability, recommended team/engineers, similar past incidents, resolution steps, and a "why" panel.
  *Analyze* is a dry run; *Analyze & save* creates the incident.
* **Incidents** – search/filter, detail drawer with timeline, status/assignee updates. Resolving requires notes, which are
  indexed into the vector store so future recommendations learn from them.
* **Model quality** – metrics, PR/calibration plots and the retrieval comparison table.

## Pipeline
| Step | Where |
|---|---|
| Detect DB incident (keywords + embedding prototypes) | `app/classifier.py` |
| Severity: XGBoost (TF-IDF + category + env + users), rules as fallback/baseline | `app/ml/severity_model.py`, `app/severity.py` |
| Team/engineer recommendation | `app/routing.py` |
| Similar incidents: LangChain + MiniLM + pgvector | `app/rag.py` |
| Resolution steps: Gemini grounded in history, approval guard | `app/rag.py` |
| SLA tracking | `app/sla.py` |
| Breach probability: calibrated XGBoost | `app/ml/` |
| Analytics | `app/analytics.py` |

## Evaluation
* **SLA breach**: chronological 60/20/20 train/calibration/test. Average precision vs prevalence, PR curve, Brier, log loss, ECE,
  reliability plot, precision/recall at a threshold chosen on the calibration slice. Features use only data with timestamp ≤
  prediction time (tested in `tests/test_core.py`); the label is never a feature.
* **Severity**: chronological 80/20; accuracy, macro-F1, within-one-level accuracy against the rule baseline and majority class.
* **Retrieval**: `scripts/eval_retrieval.py` compares embedding models and chunk sizes with hit@k, precision@k, MRR on held-out
  incidents plus built-in Spanish/German/French queries to test multilingual need. For real quality, pass `--pairs` with
  engineer-labelled `query,relevant_incident_ids` rows: category match is only a proxy.

## Caveats
* all-MiniLM-L6-v2 truncates at 256 tokens, so 700–1000-token chunks lose their tail; the eval script lets you verify (try 200).
* Seeded data is synthetic and strongly patterned, so scores are optimistic. Retrain on real history.
* Switching embedding model: set `EMBEDDING_MODEL`, drop the `langchain_pg_*` tables, re-run seed/indexing.
* No authentication is included. Put it behind your SSO/reverse proxy before exposing it.
* Tests: `pytest`. The UI was syntax-checked but not browser-tested here.


## v3 – from manual analysis to proactive incident intelligence
Built in the recommended order. Everything stays **recommend-only**: the monitor opens read-only sessions, notifications
only inform people, and any disruptive step carries `requires_approval`.

| # | Capability | Where | Status |
|---|---|---|---|
| 1 | **Copilot**: Gemini + RAG + history, grounded Q&A inside each incident; falls back to retrieved history without a key | `app/copilot.py`, `app/rag.py` | functional |
| 2 | **ML**: classifier, severity (XGBoost vs rules), calibrated SLA-breach model, feature importances, **human corrections feed retraining** (`PATCH /incidents/{id}/correction`) | `app/ml/`, `app/service.py` | functional |
| 3 | **Live PostgreSQL monitoring**: connections, blocked sessions, idle-in-tx, longest query, replication lag, deadlocks, cache hit, tps | `app/monitoring/collector.py` | functional (PostgreSQL only) |
| 4 | **Anomaly detection**: fixed safety limits + robust median/MAD baseline, 2-sample confirmation, auto-clear, auto-created incident | `app/monitoring/anomaly.py`, `monitor.py` | functional |
| 5 | **Root-cause analysis**: ranked hypotheses with the concrete evidence (blocker session, top app by connections, long query…), read-only next checks, approval-guarded actions | `app/rca.py` | functional, rule-based |
| 6 | **Escalation + notifications**: L1 on-call → L2 lead → L3 manager by severity policy, unacknowledged time, SLA state and breach probability; Slack/email/in-app | `app/escalation.py`, `app/notify.py` | functional |
| 7 | **Postmortem drafts + audit log** (who/what/when for every detection, prediction, escalation, status change) | `app/postmortem.py`, `app/audit.py` | functional |

### Monitoring a real database
By default the app monitors **its own PostgreSQL** as target `local`. To watch others, set in `.env`:
```
MONITOR_TARGETS=prod=postgresql+psycopg://monitor_user:***@prod-host:5432/postgres;replica=postgresql+psycopg://...
```
Create a least-privilege role: `CREATE ROLE monitor_user LOGIN PASSWORD '...'; GRANT pg_monitor TO monitor_user;`
(optionally `CREATE EXTENSION pg_stat_statements`). Sessions are opened READ ONLY. Set `SNAPSHOT_INCLUDE_QUERY_TEXT=false`
to redact SQL text in stored evidence (query text can contain sensitive literals).

### Try it without a real problem
Open **Live monitor → Simulate this problem**. It injects clearly-labelled synthetic metrics on target `demo` and you can
watch: anomaly → auto-created incident → RCA with evidence → escalation (notifications under Audit log) → acknowledge →
resolve → generate postmortem. *Reset demo data* removes it (simulated incidents are excluded from analytics/training).

### Notifications
`NOTIFY_CHANNELS=log` (default, in-app only). Add `slack` with `SLACK_WEBHOOK_URL`, and/or `email` with `SMTP_HOST`,
`SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`. Set `PUBLIC_BASE_URL` so links point to your deployment.

### Upgrading an existing database
`docker compose exec -T db psql -U postgres -d incidents < sql/schema.sql` (idempotent) plus `sql/migration_v3.sql`,
then re-run `python -m scripts.seed_data` if you want the new engineer roles/emails in the demo data.

### Honest limitations
* RCA is rule-based over collected evidence; it has no deployment/change feed, so it cannot correlate releases. Confidence
  is a heuristic score, not a probability. Anomaly detection is univariate (per metric); multivariate/seasonal models are a
  next step once you have weeks of real data.
* The replication-lag metric on an idle standby grows with no writes; tune thresholds per environment.
* No authentication: the audit "actor" is self-declared (name box / `X-Actor` header). Put the app behind SSO before real use.
* Monitoring targets other than PostgreSQL (MySQL, SQL Server…) need their own collector module.
* Not executed in my environment: the DB-backed flows, background loops, Slack/SMTP and Gemini calls are untested here; the
  pure logic (detection, RCA rules, escalation policy, postmortem rendering, guards) is unit-tested.
