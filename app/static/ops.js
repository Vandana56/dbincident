"use strict";
/* Operations views: live monitor, audit log, and the incident-drawer extensions (escalation, RCA, copilot, postmortem). */
{
  const actor = $("#actor"); actor.value = localStorage.getItem("actor") || "";
  actor.onchange = () => localStorage.setItem("actor", actor.value.trim());

  const LABEL = { connections_used_pct: ["Connections used", "%"], blocked_sessions: ["Blocked sessions", ""], longest_idle_in_tx_sec: ["Longest idle-in-transaction", "s"],
    replication_lag_sec: ["Replication lag", "s"], deadlocks_per_min: ["Deadlocks / min", ""], longest_query_sec: ["Longest query", "s"],
    cache_hit_pct: ["Cache hit ratio", "%"], tps: ["Transactions / sec", ""], active_sessions: ["Active sessions", ""], idle_in_tx_sessions: ["Idle-in-tx sessions", ""],
    db_size_gb: ["Database size", " GB"], temp_files_per_min: ["Temp files / min", ""] };
  const spark = (vals, bad) => {
    if (!vals || vals.length < 2) return "";
    const mn = Math.min(...vals), mx = Math.max(...vals), rng = mx - mn || 1;
    const pts = vals.map((v, i) => `${(i / (vals.length - 1) * 100).toFixed(1)},${(26 - (v - mn) / rng * 24).toFixed(1)}`).join(" ");
    return `<svg viewBox="0 0 100 28" preserveAspectRatio="none" style="width:100%;height:34px"><polyline fill="none" stroke="${bad ? "var(--bad)" : "var(--brand)"}" stroke-width="1.6" points="${pts}"/></svg>`;
  };
  const num = x => x == null ? "—" : Math.abs(x) >= 100 ? Math.round(x) : +x.toFixed(1);

  /* ---------- Live monitor ---------- */
  let mtarget = "local";
  views.monitor = async v => {
    v.innerHTML = `<h1>Live monitor</h1><p class="muted"><span class="spin"></span>Loading…</p>`;
    try {
      const info = await api("/monitor/targets");
      if (!info.targets.includes(mtarget)) mtarget = info.targets[0];
      const [ov, an] = await Promise.all([api(`/monitor/overview?target=${mtarget}&minutes=60`), api("/anomalies?limit=15")]);
      const open = new Set(an.filter(a => a.status === "open" && a.target === mtarget).map(a => a.metric));
      const keys = Object.keys(LABEL).filter(k => ov[k]);
      v.innerHTML = `<h1>Live monitor</h1>
      <div class="card"><div class="row"><div><label for="m-t">Target</label><select id="m-t">${info.targets.map(t => `<option ${t === mtarget ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></div>
        <div><label for="m-s">Demo scenario</label><select id="m-s"><option value="connection_spike">Connection spike</option><option value="blocking">Blocking transaction</option><option value="replication_lag">Replication lag</option></select></div></div>
        <div class="actions"><button id="m-c" class="ghost">Collect now</button><button id="m-sim">▶ Simulate this problem</button><button id="m-rs" class="ghost">Reset demo data</button></div>
        <p class="muted small">${info.enabled ? "" : "Background monitoring is OFF (MONITOR_ENABLED=false)."}  </p></div>
      ${keys.length ? `<div class="grid g4">${keys.map(k => `<div class="card tile"><h3>${LABEL[k][0]}</h3><div class="big" style="${open.has(k) ? "color:var(--bad)" : ""}">${num(ov[k].latest)}<span class="muted small">${LABEL[k][1]}</span></div>
        <div class="muted small">baseline ${num(ov[k].baseline)}</div>${spark(ov[k].series, open.has(k))}</div>`).join("")}</div>` : `<div class="card empty">No samples yet for “${esc(mtarget)}”. Click “Collect now”, or wait ~${info.interval_sec}s.</div>`}
      <div class="card"><h2>Detected anomalies</h2>${an.length ? `<div class="scroll"><table><thead><tr><th>When</th><th>Target</th><th>Metric</th><th>Value</th><th>Why flagged</th><th>Status</th><th>Incident</th></tr></thead><tbody>
        ${an.map(a => `<tr ${a.incident_id ? `data-inc="${a.incident_id}"` : 'style="cursor:default"'}><td class="small">${fmtDate(a.detected_at)}</td><td>${esc(a.target)}</td><td>${esc(pretty(a.metric))}</td><td>${num(a.value)}</td>
        <td class="small">${esc(a.reason)}</td><td><span class="tag ${a.status === "open" ? "bad" : "ok"}">${esc(a.status)}</span></td><td>${a.incident_id ? "#" + a.incident_id : "—"}</td></tr>`).join("")}</tbody></table></div>` : `<div class="empty">No anomalies detected yet.</div>`}</div>`;
      $("#m-t")?.addEventListener("change", e => { mtarget = e.target.value; views.monitor(v); });
      v.querySelectorAll("[data-inc]").forEach(r => r.onclick = () => openIncident(+r.dataset.inc));
      const busy = async (btn, fn, msg) => { btn.disabled = true; try { await fn(); toast(msg); views.monitor(v); } catch (e) { toast(e.message, true); btn.disabled = false; } };
      $("#m-c").onclick = e => busy(e.target, () => api("/monitor/collect", { method: "POST" }), "Collected.");
      $("#m-sim").onclick = e => { mtarget = "demo"; busy(e.target, () => api("/monitor/simulate", { method: "POST", body: JSON.stringify({ scenario: $("#m-s").value }) }), "Simulated. See the new incident under Incidents."); };
      $("#m-rs").onclick = e => busy(e.target, () => api("/monitor/simulated", { method: "DELETE" }), "Demo data removed.");
    } catch (e) { v.innerHTML = errBox(e); }
  };

  /* ---------- Audit log ---------- */
  views.audit = async v => {
    v.innerHTML = `<h1>Audit log</h1><p class="muted"><span class="spin"></span>Loading…</p>`;
    try {
      const [rows, notes] = await Promise.all([api("/audit?limit=150"), api("/notifications?limit=20")]);
      v.innerHTML = `<h1>Audit log</h1>
      <div class="card"><div class="scroll"><table><thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Entity</th><th>Details</th></tr></thead><tbody>
      ${rows.map(r => `<tr style="cursor:default"><td class="small">${fmtDate(r.at)}</td><td>${esc(r.actor)}</td><td><span class="tag">${esc(pretty(r.action))}</span></td>
      <td>${esc(r.entity || "")} ${esc(r.entity_id || "")}</td><td class="small muted">${esc(JSON.stringify(r.details)).slice(0, 160)}</td></tr>`).join("")}</tbody></table></div></div>
      <div class="card"><h2>Recent notifications</h2>${notes.length ? `<div class="scroll"><table><tbody>${notes.map(n => `<tr style="cursor:default"><td class="small">${fmtDate(n.at)}</td><td>L${n.level ?? "—"}</td><td>${esc(n.channel)}</td><td>${esc(n.recipient || "")}</td><td>${esc(n.subject)}</td><td><span class="tag ${n.status === "failed" ? "bad" : "ok"}">${esc(n.status)}</span></td></tr>`).join("")}</tbody></table></div>` : `<div class="empty">No notifications yet.</div>`}</div>`;
    } catch (e) { v.innerHTML = errBox(e); }
  };

  /* ---------- Incident drawer extensions ---------- */
  window.extendDrawer = async (i, d) => {
    const box = document.createElement("div"); d.appendChild(box);
    box.innerHTML = `<p class="muted"><span class="spin"></span>Loading evidence…</p>`;
    const [rca, esc2] = await Promise.all([api(`/incidents/${i.id}/rca`).catch(() => null), api(`/incidents/${i.id}/escalation`).catch(() => null)]);
    const open = !i.resolved_at;
    box.innerHTML = `
    ${esc2 ? `<div class="card"><h2> Escalation</h2><p><span class="tag ${esc2.level >= 3 ? "bad" : esc2.level === 2 ? "warn" : "ok"}">Level L${esc2.level || 0}</span>
      ${esc2.acknowledged ? '<span class="tag ok">acknowledged</span>' : open ? '<span class="tag warn">not acknowledged</span>' : ""}</p>
      ${esc2.history.map(h => `<div class="small">L${h.level} · ${fmtDate(h.at)} — ${esc(h.reason)}</div>`).join("") || '<p class="muted small">No escalations yet.</p>'}
      ${esc2.notifications.length ? `<details><summary class="small muted">${esc2.notifications.length} notification(s)</summary>${esc2.notifications.map(n => `<div class="small">${esc(n.channel)} → ${esc(n.recipient || "—")} · <span class="tag ${n.status === "failed" ? "bad" : "ok"}">${esc(n.status)}</span></div>`).join("")}</details>` : ""}
      <div class="actions">${open && !esc2.acknowledged ? '<button id="x-ack">✋ Acknowledge</button>' : ""}
      <select id="x-sev" style="width:auto"><option value="">Correct severity…</option>${["P1", "P2", "P3", "P4"].map(s => `<option>${s}</option>`).join("")}</select></div>
      <p class="muted small">Notifications inform people only; nothing is changed on any database.</p></div>` : ""}
    <div class="card"><h2>🔬 Root-cause analysis</h2>
      ${rca ? `<p>${esc(rca.narrative)}</p>${rca.hypotheses.map(h => `<div class="sim"><div><strong>${esc(h.cause)}</strong> <span class="tag">${Math.round(h.confidence * 100)}% evidence score</span></div>
        <div class="bar" style="margin:6px 0"><i style="width:${h.confidence * 100}%"></i></div>
        ${h.evidence.map(e => `<div class="small">• <span class="muted">${esc(e.type)}</span> ${esc(e.detail)}</div>`).join("")}
        ${h.next_checks?.length ? `<div class="small" style="margin-top:6px"><strong>Next read-only checks:</strong> ${h.next_checks.map(esc).join("; ")}</div>` : ""}
        ${h.actions.map(a => `<div class="small">→ ${esc(a.action)} <span class="tag ${a.risk === "high" ? "bad" : a.risk === "medium" ? "warn" : "ok"}">${esc(a.risk)}</span>${a.requires_approval ? ' <span class="tag warn">needs approval</span>' : ""}</div>`).join("")}</div>`).join("")}
        <p class="muted small">${esc(rca.limitations)}</p>` : '<p class="muted">No RCA yet.</p>'}
      <div class="actions"><button id="x-rca" class="ghost">${rca ? "Refresh" : "Run"} RCA with live data</button></div></div>
    <div class="card"><h2>💬 Ask the copilot</h2><textarea id="x-q" style="min-height:70px" placeholder="e.g. What should I check first? Has this happened before?"></textarea>
      <div class="actions"><button id="x-ask">Ask</button></div><div id="x-ans"></div></div>
    <div class="card"><h2>📝 Postmortem</h2><p class="muted small">Draft built from the timeline, detection, escalations, RCA and audit trail.</p>
      <div class="actions"><button id="x-pm" class="ghost">${open ? "Preview draft" : "Generate / refresh draft"}</button></div><div id="x-pmo"></div></div>`;
    const bind = (id, fn) => { const el = $(id, box); if (el) el.onclick = async () => { el.disabled = true; try { await fn(); } catch (e) { toast(e.message, true); } el.disabled = false; }; };
    bind("#x-ack", async () => { await api(`/incidents/${i.id}/ack`, { method: "POST" }); toast("Acknowledged."); openIncident(i.id); });
    bind("#x-rca", async () => { await api(`/incidents/${i.id}/rca`, { method: "POST" }); toast("RCA refreshed."); openIncident(i.id); });
    bind("#x-ask", async () => {
      const q = $("#x-q", box).value.trim(); if (q.length < 3) return toast("Type a question first.", true);
      $("#x-ans", box).innerHTML = `<p class="muted"><span class="spin"></span>Thinking…</p>`;
      const r = await api("/copilot/ask", { method: "POST", body: JSON.stringify({ question: q, incident_id: i.id }) });
      $("#x-ans", box).innerHTML = `<div class="notice" style="background:var(--brand-soft);color:var(--text);white-space:pre-wrap">${esc(r.answer)}</div>
        <p class="muted small">source: ${esc(r.source)}${r.needs_approval_notice ? " · contains disruptive suggestions: human approval required" : ""}${r.sources.length ? " · based on incidents " + r.sources.map(s => "#" + s.incident_id).join(", ") : ""}</p>`;
    });
    bind("#x-pm", async () => {
      const r = await api(`/incidents/${i.id}/postmortem`, { method: "POST" });
      $("#x-pmo", box).innerHTML = `<pre style="white-space:pre-wrap;font:13px/1.5 ui-monospace,monospace;background:var(--bg);padding:12px;border-radius:10px;max-height:420px;overflow:auto">${esc(r.markdown)}</pre>
        <div class="actions"><button class="ghost" id="x-copy">Copy markdown</button></div>`;
      $("#x-copy", box).onclick = () => navigator.clipboard.writeText(r.markdown).then(() => toast("Copied."));
    });
    const sel = $("#x-sev", box);
    if (sel) sel.onchange = async () => { if (!sel.value) return; try { await api(`/incidents/${i.id}/correction`, { method: "PATCH", body: JSON.stringify({ severity: sel.value }) }); toast("Severity corrected (used for retraining)."); openIncident(i.id); route(); } catch (e) { toast(e.message, true); } };
  };
  route();
}
