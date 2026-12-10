"use strict";

const $ = (s, e = document) => e.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;"
}[c]));

const pct = v => `${Math.round((v ?? 0) * 100)}%`;
const fmtDate = s => s ? new Date(s).toLocaleString([], {
  dateStyle: "medium",
  timeStyle: "short"
}) : "—";

const fmtMin = m => {
  if (m == null) return "—";
  const a = Math.abs(Math.round(m));
  const t = a >= 60 ? `${Math.floor(a / 60)}h ${a % 60}m` : `${a}m`;
  return m < 0 ? `overdue by ${t}` : `${t} left`;
};

const pretty = s => (s || "—").replace(/_/g, " ");
const sevBadge = s => `<span class="badge sev-${esc(s)}">${esc(s)}</span>`;
const stateBadge = s => s
  ? `<span class="badge st-${esc(s.state || s)}">${esc(pretty(s.state || s))}</span>`
  : "";


/* ---------------- Audit Actor ---------------- */

function getActorName() {
  return (localStorage.getItem("actor") || "anonymous").trim() || "anonymous";
}


/* ---------------- API Helper ---------------- */

async function api(path, opts = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(opts.headers || {}),
    "X-Actor": getActorName()
  };

  const r = await fetch(path, {
    ...opts,
    headers
  });

  if (!r.ok) {
    let d = await r.text();

    try {
      const j = JSON.parse(d);
      d = j.detail ?? d;
    } catch {
      /* plain text */
    }

    throw new Error(typeof d === "string" ? d : JSON.stringify(d));
  }

  return r.json();
}


/* ---------------- Notifications ---------------- */

function toast(msg, err = false) {
  const el = document.createElement("div");

  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;

  $("#toast").appendChild(el);

  setTimeout(() => el.remove(), 4500);
}

const errBox = e => `
  <div class="card">
    <h2>Something went wrong</h2>
    <p>${esc(e.message)}</p>
    <p class="muted small">
      Check that the database is running and the schema/seed data are loaded (see README).
    </p>
  </div>`;


/* ---------------- Charts ---------------- */

function bars(obj, { fmt = v => v, cls = "" } = {}) {
  const ent = Object.entries(obj || {}).filter(([k]) => k !== "null");

  if (!ent.length) {
    return `<p class="muted">No data yet.</p>`;
  }

  const max = Math.max(...ent.map(([, v]) => v)) || 1;

  return ent.map(([k, v]) => `
    <div class="bar-row">
      <span class="bar-label" title="${esc(k)}">${esc(pretty(k))}</span>
      <div class="bar">
        <i class="${cls}" style="width:${(v / max * 100).toFixed(1)}%"></i>
      </div>
      <span class="bar-val">${esc(fmt(v))}</span>
    </div>
  `).join("");
}

const countdown = deadline =>
  `<span class="cd" data-deadline="${esc(deadline)}"></span>`;

function tick() {
  document.querySelectorAll(".cd").forEach(el => {
    el.textContent = fmtMin(
      (new Date(el.dataset.deadline) - Date.now()) / 60000
    );
  });
}

setInterval(tick, 15000);


/* ---------------- Dashboard ---------------- */

async function dashboard(v) {
  v.innerHTML = `
    <h1>Dashboard</h1>
    <p class="muted"><span class="spin"></span>Loading…</p>
  `;

  try {
    const [s, risk, wl] = await Promise.all([
      api("/analytics/summary"),
      api("/analytics/at-risk"),
      api("/analytics/workload")
    ]);

    v.innerHTML = `
      <h1>Dashboard</h1>

      <div class="grid g4">
        <div class="card kpi">
          <div class="v">${s.open ?? 0}</div>
          <div class="l">Open incidents</div>
        </div>

        <div class="card kpi">
          <div class="v" style="color:var(--bad)">
            ${s.open_already_breached ?? 0}
          </div>
          <div class="l">Open &amp; past SLA deadline</div>
        </div>

        <div class="card kpi">
          <div class="v">
            ${s.sla_breach_rate == null ? "—" : pct(s.sla_breach_rate)}
          </div>
          <div class="l">Historical SLA breach rate</div>
        </div>

        <div class="card kpi">
          <div class="v">${s.total ?? 0}</div>
          <div class="l">Total incidents</div>
        </div>
      </div>

      <div class="card">
        <h2> Open incidents ranked by breach risk</h2>
        ${riskTable(risk)}
      </div>

      <div class="grid g2">
        <div class="card">
          <h2>By severity</h2>
          ${bars(s.by_severity)}
        </div>

        <div class="card">
          <h2>By category</h2>
          ${bars(s.by_category)}
        </div>

        <div class="card">
          <h2>SLA breach rate by severity</h2>
          ${bars(s.breach_rate_by_severity, { fmt: pct, cls: "bad" })}
        </div>

        <div class="card">
          <h2>Mean resolution time (min) by category</h2>
          ${bars(s.mean_resolution_min_by_category, {
            fmt: v => Math.round(v)
          })}
        </div>

        <div class="card" style="grid-column:1/-1">
          <h2>Engineer workload (open incidents)</h2>

          ${bars(
            Object.fromEntries(
              wl.map(w => [
                `${w.name}${w.on_call ? " ⏰" : ""}`,
                w.open_incidents
              ])
            ),
            { cls: "warn" }
          )}

          <p class="muted small">⏰ = on call</p>
        </div>
      </div>
    `;

    tick();

    v.querySelectorAll("[data-open]").forEach(r => {
      r.onclick = () => openIncident(+r.dataset.open);
    });

  } catch (e) {
    v.innerHTML = errBox(e);
  }
}


function riskTable(rows) {
  if (!rows.length) {
    return `<div class="empty"> No open incidents.</div>`;
  }

  return `
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>Incident</th>
            <th>Sev</th>
            <th>SLA</th>
            <th>Time</th>
            <th style="min-width:130px">Breach probability</th>
          </tr>
        </thead>

        <tbody>
          ${rows.map(r => `
            <tr data-open="${r.incident_id}">
              <td>${r.incident_id}</td>
              <td>${esc(r.title)}</td>
              <td>${sevBadge(r.severity)}</td>
              <td>${stateBadge(r.state)}</td>
              <td>${countdown(r.deadline)}</td>

              <td>
                <div class="bar">
                  <i class="${
                    r.breach_probability >= .7
                      ? "bad"
                      : r.breach_probability >= .4
                        ? "warn"
                        : ""
                  }" style="width:${r.breach_probability * 100}%"></i>
                </div>

                <span class="small muted">
                  ${pct(r.breach_probability)}
                </span>
              </td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}


/* ---------------- Analyze ---------------- */

const EXAMPLES = [
  {
    label: "Too many connections",
    title: "Checkout failing: too many connections",
    description: "Application errors: remaining connection slots are reserved for superuser. Connection pool exhausted on the Postgres primary since 10:05.",
    environment: "production",
    affected_users: 1500
  },
  {
    label: "Replica lagging",
    title: "Reporting replica 25 minutes behind",
    description: "Replication lag on the standby keeps growing, dashboards show stale data.",
    environment: "production",
    affected_users: 120
  },
  {
    label: "Backup failed",
    title: "Nightly backup failed",
    description: "The backup job failed with a snapshot error on the SQL Server instance.",
    environment: "staging",
    affected_users: 0
  },
  {
    label: "Not a DB issue",
    title: "Printer out of toner",
    description: "The 3rd floor printer shows an empty toner warning.",
    environment: "production",
    affected_users: 3
  }
];


function analyzeView(v) {
  v.innerHTML = `
    <h1>New incident</h1>


    <div class="card">

      <div class="chips">
        ${EXAMPLES.map((e, i) =>
          `<button class="chip" data-ex="${i}">${esc(e.label)}</button>`
        ).join("")}
      </div>

      <label for="f-title">Title</label>
      <input id="f-title" maxlength="200"
        placeholder="e.g. Orders API timing out, DB CPU at 100%">

      <label for="f-desc">Description</label>
      <textarea id="f-desc"
        placeholder="Symptoms, error messages, when it started, what changed…"></textarea>

      <div class="row">
        <div>
          <label for="f-env">Environment</label>
          <select id="f-env">
            <option>production</option>
            <option>staging</option>
            <option>development</option>
          </select>
        </div>

        <div>
          <label for="f-users">Users affected (approx.)</label>
          <input id="f-users" type="number" min="0" value="0">
        </div>
      </div>

      <label for="f-engine">
        Database engine <span class="muted">(optional – auto-detected)</span>
      </label>

      <select id="f-engine">
        <option value="">Auto-detect</option>
        <option>postgresql</option>
        <option>mysql</option>
        <option>sqlserver</option>
        <option>oracle</option>
        <option>mongodb</option>
      </select>

      <div class="actions">
        <button id="b-dry">Analyze</button>
        <button id="b-save" class="ghost">Analyze &amp; save as incident</button>
      </div>
    </div>

    <div id="result"></div>
  `;

  v.querySelectorAll("[data-ex]").forEach(b => {
    b.onclick = () => {
      const e = EXAMPLES[b.dataset.ex];

      $("#f-title").value = e.title;
      $("#f-desc").value = e.description;
      $("#f-env").value = e.environment;
      $("#f-users").value = e.affected_users;
    };
  });

  const run = async persist => {
    const body = {
      title: $("#f-title").value.trim(),
      description: $("#f-desc").value.trim(),
      environment: $("#f-env").value,
      affected_users: +$("#f-users").value || 0,
      db_engine: $("#f-engine").value || null
    };

    if (body.title.length < 3 || body.description.length < 3) {
      return toast("Please add a title and description.", true);
    }

    const btns = v.querySelectorAll(".actions button");
    btns.forEach(b => b.disabled = true);

    $("#result").innerHTML = `
      <div class="card">
        <span class="spin"></span>
        Analyzing… the first request can take a little longer while models warm up.
      </div>
    `;

    try {
      const r = await api(
        persist ? "/incidents" : "/analyze",
        {
          method: "POST",
          body: JSON.stringify(body)
        }
      );

      $("#result").innerHTML =
        (r.incident_id
          ? `<div class="card">
               <span class="tag ok">Saved as incident #${r.incident_id}</span>
               — find it under Incidents.
             </div>`
          : "") + renderAnalysis(r);

      tick();

    } catch (e) {
      $("#result").innerHTML = errBox(e);
    }

    btns.forEach(b => b.disabled = false);
  };

  $("#b-dry").onclick = () => run(false);
  $("#b-save").onclick = () => run(true);
}


/* ---------------- Analysis Results ---------------- */

function renderAnalysis(r) {
  const c = r.classification;

  if (!r.severity) {
    return `
      <div class="card">
        <h2>Not identified as a database incident</h2>

        <p>
          Database confidence is ${pct(c.confidence)},
          below the threshold. No database workflow was applied.
        </p>

        <p class="muted small">
          Add details such as error messages, engine names or symptoms
          (locks, replication, connections…) and try again.
        </p>
      </div>
    `;
  }

  const b = r.breach_prediction;
  const sv = r.severity;
  const sla = r.sla;
  const t = r.recommended_team;

  const probs = sv.probabilities
    ? `<div style="margin-top:8px">
         ${bars(sv.probabilities, { fmt: v => pct(v) })}
       </div>`
    : "";

  return `
    <div class="grid g4">

      <div class="card tile">
        <h3>Detected</h3>
        <div class="big">${esc(pretty(c.subtype))}</div>
        <div class="muted small">
          ${esc(c.engine || "engine unknown")} · confidence ${pct(c.confidence)}
        </div>
      </div>

      <div class="card tile">
        <h3>Severity</h3>
        <div class="big">${sevBadge(sv.severity)}</div>

        <div class="muted small">
          ${sv.source === "xgboost" ? "ML model" : "rule-based"}
          ${
            sv.rule_baseline && sv.rule_baseline !== sv.severity
              ? ` (rules say ${esc(sv.rule_baseline)})`
              : ""
          }
        </div>

        ${probs}
      </div>

      <div class="card tile">
        <h3>SLA</h3>
        <div class="big">${countdown(sla.deadline)}</div>

        <div>
          ${stateBadge(sla)}
          <span class="muted small">due ${fmtDate(sla.deadline)}</span>
        </div>
      </div>

      <div class="card tile">
        <h3>Breach risk</h3>
        <div class="big">${pct(b.probability)}</div>

        <div class="bar">
          <i class="${
            b.probability >= .7
              ? "bad"
              : b.probability >= .4
                ? "warn"
                : ""
          }" style="width:${b.probability * 100}%"></i>
        </div>

        <div class="muted small">
          ${b.high_risk ? "high risk" : "within expected range"}
          ·
          ${b.source === "xgboost_calibrated"
            ? "calibrated ML"
            : "heuristic (train the model)"}
        </div>
      </div>

    </div>

    <div class="grid g2">

      <div class="card">
        <h2>👥 Recommended team</h2>

        ${
          t
            ? `
              <p>
                <strong>${esc(t.team)}</strong>
                <span class="muted small">
                  (${t.team_open_incidents} open incidents)
                </span>
              </p>

              ${t.engineers.map((e, i) => `
                <div>
                  ${i === 0 ? "🥇" : "•"}
                  ${esc(e.name)}
                  ${e.on_call ? '<span class="tag ok">on call</span>' : ""}
                  <span class="muted small">
                    ${e.open_incidents} open
                  </span>
                </div>
              `).join("")}

              <p class="muted small">
                Suggestion only — a person decides on assignment.
              </p>
            `
            : `<p class="muted">No teams configured.</p>`
        }
      </div>

      <div class="card">
        <h2> Similar past incidents</h2>

        ${
          r.similar_incidents.length
            ? r.similar_incidents.map(s => `
                <div class="sim">
                  <div>
                    <strong>#${s.incident_id}</strong>
                    ${esc(s.title)}
                    ${sevBadge(s.severity)}
                    <span class="tag">${pct(s.similarity)} match</span>
                  </div>

                  <div class="small muted">
                    Resolved in ${
                      s.resolution_minutes
                        ? Math.round(s.resolution_minutes) + " min"
                        : "—"
                    }
                  </div>

                  <div class="small">${esc(s.resolution_notes)}</div>
                </div>
              `).join("")
            : `<p class="muted">No similar incidents found yet.</p>`
        }
      </div>

    </div>

    <div class="card">
      <h2>🛠 Suggested resolution steps</h2>

      ${r.resolution.steps.map((s, i) => `
        <div class="step">
          <div class="num">${i + 1}</div>

          <div>
            <div>${esc(s.action)}</div>

            <div class="small muted">${esc(s.rationale)}</div>

            <div style="margin-top:4px">
              <span class="tag ${
                s.risk === "high"
                  ? "bad"
                  : s.risk === "medium"
                    ? "warn"
                    : "ok"
              }">${esc(s.risk)} risk</span>

              ${
                s.requires_approval
                  ? '<span class="tag warn">needs human approval</span>'
                  : ""
              }
            </div>
          </div>
        </div>
      `).join("")}

      <div class="notice">
        ${esc(r.resolution.notice)}
        <span class="muted small">
          (source: ${esc(r.resolution.source)})
        </span>
      </div>
    </div>

    <details class="card">
      <summary><strong>Why this prediction?</strong></summary>

      <p class="small muted">
        Severity signals:
        ${esc((sv.reasons || []).join(", ") || "none")}
      </p>

      <div class="scroll">
        <table>
          <tbody>
            ${Object.entries(r.features_used).map(([k, x]) => `
              <tr>
                <td>${esc(pretty(k))}</td>
                <td>
                  ${
                    x == null
                      ? "—"
                      : esc(typeof x === "number" ? +x.toFixed(2) : x)
                  }
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </details>
  `;
}


/* ---------------- Incidents ---------------- */

const filt = {
  q: "",
  status: "",
  severity: ""
};

async function incidentsView(v) {
  v.innerHTML = `
    <h1>Incidents</h1>

    <div class="card">
      <div class="filters">
        <input id="q"
          placeholder="Search title or description…"
          value="${esc(filt.q)}">

        <select id="st">
          <option value="">All statuses</option>
          ${["open", "investigating", "mitigated", "resolved"].map(s =>
            `<option ${filt.status === s ? "selected" : ""}>${s}</option>`
          ).join("")}
        </select>

        <select id="sv">
          <option value="">All severities</option>
          ${["P1", "P2", "P3", "P4"].map(s =>
            `<option ${filt.severity === s ? "selected" : ""}>${s}</option>`
          ).join("")}
        </select>
      </div>
    </div>

    <div class="card" id="list">
      <span class="spin"></span>Loading…
    </div>
  `;

  let timer;

  const load = async () => {
    Object.assign(filt, {
      q: $("#q").value,
      status: $("#st").value,
      severity: $("#sv").value
    });

    const qs = new URLSearchParams(
      Object.entries(filt).filter(([, x]) => x)
    ).toString();

    try {
      const rows = await api("/incidents?" + qs);

      $("#list").innerHTML = rows.length
        ? `
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>Title</th>
                  <th>Sev</th>
                  <th>Status</th>
                  <th>SLA</th>
                  <th>Team</th>
                  <th>Created</th>
                </tr>
              </thead>

              <tbody>
                ${rows.map(r => `
                  <tr data-open="${r.id}">
                    <td>${r.id}</td>

                    <td>
                      ${esc(r.title)}
                      <div class="muted small">
                        ${esc(pretty(r.category))}
                      </div>
                    </td>

                    <td>${sevBadge(r.severity)}</td>
                    <td>${esc(r.status)}</td>
                    <td>${stateBadge(r.sla)}</td>
                    <td>${esc(r.team || "—")}</td>
                    <td class="small">${fmtDate(r.created_at)}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        `
        : `<div class="empty">No incidents match your filters.</div>`;

      $("#list").querySelectorAll("[data-open]").forEach(r => {
        r.onclick = () => openIncident(+r.dataset.open);
      });

    } catch (e) {
      $("#list").innerHTML = errBox(e);
    }
  };

  $("#q").oninput = () => {
    clearTimeout(timer);
    timer = setTimeout(load, 300);
  };

  $("#st").onchange = $("#sv").onchange = load;

  load();
}


/* ---------------- Incident Details ---------------- */

async function openIncident(id) {
  const d = $("#drawer");
  d.hidden = false;

  d.innerHTML = `
    <button class="close" id="x">Close ✕</button>
    <p><span class="spin"></span>Loading…</p>
  `;

  $("#x").onclick = () => d.hidden = true;

  try {
    const [i, engs] = await Promise.all([
      api(`/incidents/${id}`),
      api("/engineers")
    ]);

    const open = !i.resolved_at;
    const team = engs.filter(e => e.team_id === i.team_id);

    d.innerHTML = `
      <button class="close" id="x">Close ✕</button>

      <h1>#${i.id} ${esc(i.title)}</h1>

      <p>
        ${sevBadge(i.severity)}
        <span class="tag">${esc(i.status)}</span>
        ${open ? stateBadge(i.sla) + " " + countdown(i.sla_deadline) : ""}
      </p>

      <div class="card">
        <p>${esc(i.description)}</p>

        <p class="small muted">
          ${esc(pretty(i.category))}
          · ${esc(i.db_engine || "engine unknown")}
          · ${esc(i.environment)}
          · ${i.affected_users} users
          · team ${esc(i.team || "—")}
          · assignee ${esc(i.assignee || "unassigned")}
          <br>

          Created ${fmtDate(i.created_at)}
          · SLA due ${fmtDate(i.sla_deadline)}
          ${i.resolved_at ? " · resolved " + fmtDate(i.resolved_at) : ""}
        </p>

        ${
          i.resolution_notes
            ? `<p><strong>Resolution:</strong> ${esc(i.resolution_notes)}</p>`
            : ""
        }
      </div>

      ${
        open
          ? `
            <div class="card">
              <h2>Update</h2>

              <label for="u-st">Status</label>

              <select id="u-st">
                ${["open", "investigating", "mitigated", "resolved"].map(s =>
                  `<option ${s === i.status ? "selected" : ""}>${s}</option>`
                ).join("")}
              </select>

              <label for="u-as">Assignee</label>

              <select id="u-as">
                <option value="">
                  ${i.assignee ? "keep " + esc(i.assignee) : "unassigned"}
                </option>

                ${team.map(e => `
                  <option value="${e.id}">
                    ${esc(e.name)}${e.on_call ? " (on call)" : ""}
                  </option>
                `).join("")}
              </select>

              <div id="u-nw" hidden>
                <label for="u-notes">Resolution notes (required)</label>
                <textarea id="u-notes"
                  placeholder="What fixed it? These notes feed future recommendations."></textarea>
              </div>

              <div class="actions">
                <button id="u-go">Save update</button>
                <button id="u-ai" class="ghost">Get recommendations</button>
              </div>
            </div>
          `
          : ""
      }

      <div id="ai"></div>

      <div class="card">
        <h2>Timeline</h2>

        <ul class="timeline">
          ${i.events.map(e => `
            <li>
              <strong>${esc(pretty(e.event_type))}</strong>
              ${e.to_status ? "→ " + esc(e.to_status) : ""}
              <span class="muted small">${fmtDate(e.at)}</span>
            </li>
          `).join("")}
        </ul>
      </div>
    `;

    $("#x").onclick = () => d.hidden = true;

    tick();

    if (window.extendDrawer) {
      window.extendDrawer(i, d);
    }

    if (open) {
      $("#u-st").onchange = () => {
        $("#u-nw").hidden = $("#u-st").value !== "resolved";
      };

      $("#u-go").onclick = async () => {
        const status = $("#u-st").value;
        const notes = ($("#u-notes")?.value || "").trim();

        if (status === "resolved" && !notes) {
          return toast("Resolution notes are required.", true);
        }

        try {
          await api(`/incidents/${id}/status`, {
            method: "PATCH",
            body: JSON.stringify({
              status,
              assignee_id: +$("#u-as").value || null,
              resolution_notes: notes || null
            })
          });

          toast("Incident updated.");
          openIncident(id);
          route();

        } catch (e) {
          toast(e.message, true);
        }
      };

      $("#u-ai").onclick = async () => {
        $("#ai").innerHTML = `
          <div class="card">
            <span class="spin"></span>Analyzing…
          </div>
        `;

        try {
          $("#ai").innerHTML = renderAnalysis(
            await api("/analyze", {
              method: "POST",
              body: JSON.stringify({
                title: i.title,
                description: i.description,
                environment: i.environment,
                affected_users: i.affected_users,
                db_engine: i.db_engine
              })
            })
          );

          tick();

        } catch (e) {
          $("#ai").innerHTML = errBox(e);
        }
      };
    }

  } catch (e) {
    d.innerHTML = `
      <button class="close" id="x">Close ✕</button>
      ${errBox(e)}
    `;

    $("#x").onclick = () => d.hidden = true;
  }
}


/* ---------------- Model Quality ---------------- */

const metricRows = (o, hints = {}) =>
  Object.entries(o)
    .filter(([, x]) => typeof x === "number" || x === null)
    .map(([k, x]) => `
      <tr>
        <td>
          ${esc(pretty(k))}
          <div class="muted small">${esc(hints[k] || "")}</div>
        </td>

        <td>
          <strong>${x == null ? "—" : +x.toFixed(3)}</strong>
        </td>
      </tr>
    `).join("");


async function qualityView(v) {
  v.innerHTML = `
    <h1>Model quality</h1>
    <p class="muted"><span class="spin"></span>Loading…</p>
  `;

  try {
    const m = await api("/models/info");

    const missing = cmd =>
      `<p class="muted">Not trained yet. Run <code>${cmd}</code>.</p>`;

    const H = {
      calibrated_avg_precision: "Higher is better; compare with prevalence",
      calibrated_brier: "Lower is better (probability error)",
      calibrated_ece: "Lower is better (calibration gap)",
      test_prevalence: "Share of incidents that breach",
      threshold: "Alert threshold chosen for ≥80% precision"
    };

    v.innerHTML = `
      <h1>Model quality</h1>

      <div class="card">
        <h2>SLA-breach model (XGBoost, calibrated)</h2>

        ${
          m.breach
            ? `
              <div class="scroll">
                <table>
                  <tbody>${metricRows(m.breach, H)}</tbody>
                </table>
              </div>

              ${
                m.breach_plot
                  ? `<p>
                      <img class="plot"
                        src="${m.breach_plot}?t=${Date.now()}"
                        alt="Precision-recall and calibration curves">
                    </p>`
                  : ""
              }
            `
            : missing("python -m app.ml.train")
        }
      </div>

      <div class="card">
        <h2>Severity model (XGBoost vs rules)</h2>

        ${
          m.severity
            ? `
              <div class="grid g2">
                <div>
                  <h2 class="small">XGBoost</h2>
                  <table>
                    <tbody>${metricRows(m.severity.xgboost)}</tbody>
                  </table>
                </div>

                <div>
                  <h2 class="small">Rule baseline</h2>
                  <table>
                    <tbody>${metricRows(m.severity.rule_baseline)}</tbody>
                  </table>
                </div>
              </div>

              <p class="muted small">
                Majority-class accuracy:
                ${pct(m.severity.majority_class_accuracy)}
                · confusion matrix rows = actual P1–P4:
                ${esc(JSON.stringify(m.severity.confusion_matrix))}
              </p>
            `
            : missing("python -m app.ml.severity_model")
        }
      </div>

      <div class="card">
        <h2>Retrieval &amp; embedding comparison</h2>

        ${
          m.retrieval
            ? `
              <div class="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Model</th>
                      <th>Chunk</th>
                      <th>Query set</th>
                      <th>n</th>
                      <th>hit@5</th>
                      <th>prec@5</th>
                      <th>MRR</th>
                    </tr>
                  </thead>

                  <tbody>
                    ${m.retrieval.map(r => `
                      <tr style="cursor:default">
                        <td>${esc(r.model)}</td>
                        <td>${r.chunk_size}</td>
                        <td>${esc(r.query_set)}</td>
                        <td>${r.n_queries}</td>
                        <td>${r["hit@5"]}</td>
                        <td>${r["precision@5"]}</td>
                        <td>${r.mrr}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>

              <p class="muted small">
                Use this to decide chunk size and whether a multilingual
                model is needed (look at the cross-lingual rows).
              </p>
            `
            : missing("python -m scripts.eval_retrieval --models …")
        }
      </div>
    `;

  } catch (e) {
    v.innerHTML = errBox(e);
  }
}


/* ---------------- Router ---------------- */

const views = {
  dashboard,
  analyze: analyzeView,
  incidents: incidentsView,
  quality: qualityView
};

function route() {
  let name = (location.hash.replace(/^#\//, "") || "dashboard");

  const m = name.match(/^incident\/(\d+)$/);

  if (m) {
    name = "incidents";
    setTimeout(() => openIncident(+m[1]), 0);
  }

  const key = views[name] ? name : "dashboard";

  document.querySelectorAll("#nav a").forEach(a => {
    a.classList.toggle("active", a.dataset.r === key);
  });

  views[key]($("#view"));
}

addEventListener("hashchange", () => {
  $("#drawer").hidden = true;
  route();
});

document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    $("#drawer").hidden = true;
  }
});


/* ---------------- Audit Actor Name Input ---------------- */

const actorInput = $("#actor");

if (actorInput) {
  // Restore the saved name when the page loads.
  actorInput.value = localStorage.getItem("actor") || "";

  // Save the name whenever the user edits the input.
  actorInput.addEventListener("input", () => {
    localStorage.setItem(
      "actor",
      actorInput.value.trim().slice(0, 40)
    );
  });
}


/* ---------------- Initialize Application ---------------- */

route();