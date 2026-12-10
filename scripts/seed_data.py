"""Generate synthetic history so the whole pipeline can run.  Run: python -m scripts.seed_data
Resolution time depends on severity, assignee workload and churn -> the model has real signal to learn."""
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app import sla
from app.db import engine
from app.rag import index_incident

random.seed(7)
TEAMS = {
    "DB-Support-Postgres": ["postgresql", "deadlock", "slow_query", "replication_lag", "connection_exhaustion",
                            "storage_full", "backup_failure", "availability", "corruption"],
    "DB-Support-SQLServer": ["sqlserver", "deadlock", "slow_query", "storage_full", "backup_failure", "availability"],
    "DB-Support-MySQL-Mongo": ["mysql", "mongodb", "replication_lag", "slow_query", "connection_exhaustion", "availability"],
}
ENG_FOR_TEAM = {"DB-Support-Postgres": "postgresql", "DB-Support-SQLServer": "sqlserver", "DB-Support-MySQL-Mongo": "mysql"}
TEMPLATES = {
    "deadlock": ("Deadlocks on orders table", "Sessions blocked, deadlock detected in {e} logs, lock timeout errors for checkout",
                 "Identified blocking chain via pg_locks/DMVs, terminated blocker after approval, reordered updates in the batch job."),
    "connection_exhaustion": ("Too many connections", "Application errors: remaining connection slots reserved, connection pool exhausted on {e}",
                              "Raised pool limits temporarily, fixed leaking service, deployed pgbouncer transaction pooling."),
    "slow_query": ("Slow queries and high CPU", "Dashboard query timeout, full table scan, high CPU on {e}, missing index suspected",
                   "Analyzed execution plan, created covering index concurrently, refreshed statistics."),
    "replication_lag": ("Replica lagging", "Replication lag of 20 minutes on {e} standby, reports show stale data",
                        "Found long transaction on primary blocking WAL replay, cancelled it, resized replica IOPS."),
    "storage_full": ("Disk almost full", "No space left on device for {e} data volume, writes failing",
                     "Archived old partitions, rotated logs, expanded volume, added disk usage alerts."),
    "backup_failure": ("Nightly backup failed", "Backup job failed on {e}, snapshot error and pg_dump exit code 1",
                       "Fixed expired credentials for backup storage, re-ran backup and verified restore test."),
    "corruption": ("Checksum errors", "Invalid page header and checksum errors reported by {e}, data inconsistency",
                   "Failed over to healthy replica, reindexed affected tables, restored one table from backup."),
    "availability": ("Database unreachable", "Database down: cannot connect to {e} primary, failover did not complete",
                     "Restarted instance after crash recovery, promoted standby, reviewed OOM events."),
}
SUFFIX = {"P1": " Full production outage, all customers impacted.", "P2": " Major degradation for many users.",
          "P3": " Intermittent errors reported by some users.", "P4": " Minor impact, no customer complaints."}
BASE = {"P1": 40, "P2": 120, "P3": 280, "P4": 700}
SEV_W = {"P1": 0.1, "P2": 0.25, "P3": 0.4, "P4": 0.25}


def main(n=700):
    now = datetime.now(timezone.utc)
    with engine.begin() as c:
        c.execute(text("TRUNCATE incident_events, incidents, engineers, teams RESTART IDENTITY CASCADE"))
        team_ids, engs = {}, {}
        for name, spec in TEAMS.items():
            team_ids[name] = c.execute(text("INSERT INTO teams(name,specialties) VALUES(:n,:s) RETURNING id"),
                                       {"n": name, "s": spec}).scalar_one()
            engs[name] = []
            for i in range(4):
                engs[name].append(c.execute(text(
                    "INSERT INTO engineers(name,team_id,skills,on_call,email,role) VALUES(:n,:t,:s,:o,:em,:r) RETURNING id"),
                    {"n": f"{name.split('-')[-1]}-eng{i+1}", "t": team_ids[name], "s": spec, "o": i == 0,
                    "em": f"{name.split('-')[-1].lower()}-eng{i+1}@example.com", "r": "lead" if i == 1 else "engineer"}).scalar_one())

        c.execute(text("INSERT INTO engineers(name,team_id,skills,on_call,email,role) VALUES('Duty Manager',NULL,'{}',false,'manager@example.com','manager')"))
        times = sorted(now - timedelta(days=240) + timedelta(minutes=random.uniform(0, 240 * 1440 - 600)) for _ in range(n))
        load: dict[int, list[datetime]] = {}
        records = []
        for created in times:
            team = random.choice(list(TEAMS))
            eng_id = random.choice(engs[team])
            sub = random.choice([s for s in TEAMS[team] if s in TEMPLATES])
            sev = random.choices(list(SEV_W), weights=SEV_W.values())[0]
            engine_name = ENG_FOR_TEAM[team]
            title, desc, resolution = TEMPLATES[sub]
            desc = desc + SUFFIX[sev]
            users = int(random.lognormvariate({"P1": 6, "P2": 4.5, "P3": 3, "P4": 1.5}[sev], 1))
            wl = sum(1 for r in load.get(eng_id, []) if r > created)
            mins = BASE[sev] * random.lognormvariate(0, 0.45) * (1 + 0.25 * wl) * (1.2 if sub == "corruption" else 1)
            resolved = created + timedelta(minutes=mins)
            load.setdefault(eng_id, []).append(resolved)
            n_changes = 1 + int(mins / sla.POLICY_MIN[sev] * 3 + random.random() * 2)
            iid = c.execute(text("""INSERT INTO incidents(title,description,resolution_notes,category,db_engine,environment,
                severity,status,affected_users,team_id,initial_assignee_id,created_at,resolved_at,sla_deadline)
                VALUES(:t,:d,:r,:c,:e,'production',:s,'resolved',:u,:team,:a,:cr,:rs,:dl) RETURNING id"""),
                {"t": title, "d": desc.format(e=engine_name), "r": resolution, "c": sub, "e": engine_name, "s": sev,
                 "u": users, "team": team_ids[team], "a": eng_id, "cr": created, "rs": resolved,
                 "dl": sla.deadline(created, sev)}).scalar_one()
            ev = [("created", None, "open", created)]
            ev += [("status_change", "open", "investigating", created + timedelta(minutes=random.uniform(0, mins)))
                   for _ in range(n_changes)]
            ev.append(("status_change", "mitigated", "resolved", resolved))
            for et, f, t, at in ev:
                c.execute(text("INSERT INTO incident_events(incident_id,event_type,from_status,to_status,at) "
                               "VALUES(:i,:et,:f,:t,:at)"), {"i": iid, "et": et, "f": f, "t": t, "at": at})
            records.append({"id": iid, "title": title, "description": desc.format(e=engine_name),
                            "resolution_notes": resolution, "category": sub, "severity": sev})

        # a few currently-open incidents for analytics / at-risk demo
        for k in range(6):
            team = random.choice(list(TEAMS)); sev = random.choice(["P1", "P2", "P3"])
            created = now - timedelta(minutes=random.randint(10, 200))
            c.execute(text("""INSERT INTO incidents(title,description,category,db_engine,environment,severity,status,
                affected_users,team_id,initial_assignee_id,created_at,sla_deadline)
                VALUES('Open: slow queries','High CPU and query timeout',:c,:e,'production',:s,'investigating',
                :u,:t,:a,:cr,:dl)"""), {"c": "slow_query", "e": ENG_FOR_TEAM[team], "s": sev, "u": random.randint(5, 900),
                                        "t": team_ids[team], "a": random.choice(engs[team]), "cr": created,
                                        "dl": sla.deadline(created, sev)})
    print(f"Seeded {n} resolved incidents. Indexing into pgvector (first run downloads the embedding model)...")
    for r in records:
        index_incident(r)
    print("Done.")


if __name__ == "__main__":
    main()
