/* Agent Monitoring: cards from real execution records; per-agent logs, executions and output. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, clock, timeAgo, renderSidebar, LiveSocket, projectPicker, statusBadge, fmtMs } = window.DF;
  const $ = (id) => document.getElementById(id);
  let pid = null, selected = new URLSearchParams(location.search).get("agent"), timer = null;
  renderSidebar("agents");
  const ROLE = {
    memory: ["hook", "Runs around every workflow step, recording decisions, files, tasks and errors"],
    supervisor: ["hook", "Runs around every workflow step: dependency checks, file locks, retry decisions, escalations"],
    debugging: ["loop", "Called by the self-healing test loop whenever tests fail"],
  };

  async function loadGrid() {
    const [agents, wf] = await Promise.all([api(`/api/projects/${pid}/agents`), api(`/api/projects/${pid}/workflow`)]);
    const nodes = Object.fromEntries(wf.nodes.map((n) => [n.agent_id, n]));
    $("grid").innerHTML = agents.map((a) => {
      const node = nodes[a.id];
      const role = ROLE[a.id];
      let status = node ? node.status : a.status;
      let task;
      if (node) {
        task = node.status === "running" ? "Working on its workflow step" : node.error
          || (node.result && node.result.summary) || "Workflow step " + node.status.replace("_", " ");
      } else if (role) {
        task = role[1];
        if (role[0] === "hook") status = wf.active ? "running" : wf.nodes.length ? "completed" : "pending";
      } else {
        task = a.implemented ? "Not scheduled in this project yet" : "Not implemented yet";
      }
      return `<div class="card agent-card ${a.id === selected ? "selected" : ""}" data-id="${a.id}">
        <div class="row"><b>${escapeHtml(a.name)}</b><span class="spacer"></span>${statusBadge(status === "waiting" ? "pending" : status)}</div>
        <div class="desc">${escapeHtml(a.description)}</div>
        <dl class="kv"><dt>${role ? "Role" : "Current task"}</dt><dd class="clamp">${escapeHtml(task)}</dd>
          <dt>Last run</dt><dd>${fmtMs(a.last_duration_ms)}</dd>
          <dt>Last activity</dt><dd>${a.last_started_at ? timeAgo(a.last_started_at) : "–"}</dd>
          <dt>Completed runs</dt><dd>${a.completed_runs}</dd></dl></div>`;
    }).join("");
    if (selected) loadDetail(selected, agents.find((a) => a.id === selected));
  }

  async function loadDetail(id, agent) {
    $("detail").classList.remove("hidden");
    $("d-title").textContent = agent ? `${agent.name} Agent` : id;
    $("d-sub").textContent = agent && agent.depends_on.length ? `Depends on: ${agent.depends_on.join(", ")}` : "";
    const [logs, runs] = await Promise.all([api(`/api/projects/${pid}/logs?agent_id=${id}&limit=200`),
                                            api(`/api/projects/${pid}/agents/${id}/executions`)]);
    $("tab-logs").innerHTML = logs.length ? logs.map((e) => `<div class="feed-line ${escapeHtml(e.level)}"><span class="feed-time">${clock(e.created_at)}</span>
      <span><span class="feed-type">${escapeHtml(e.event_type)}</span>${escapeHtml(e.message)}</span></div>`).join("") : `<div class="empty">No log entries for this agent yet.</div>`;
    $("tab-runs").innerHTML = runs.length ? `<table class="table"><tr><th>Started</th><th>Status</th><th>Duration</th><th>Error</th></tr>${runs.map((r) =>
      `<tr><td>${new Date(r.started_at).toLocaleString()}</td><td>${statusBadge(r.status)}</td><td>${fmtMs(r.duration_ms)}</td><td class="mono">${escapeHtml(r.error || "")}</td></tr>`).join("")}</table>`
      : `<div class="empty">No executions yet.</div>`;
    try {
      const out = await api(`/api/projects/${pid}/agents/${id}/output`);
      $("tab-output").innerHTML = `<pre class="code" style="padding:12px;white-space:pre-wrap">${escapeHtml(JSON.stringify(out, null, 2))}</pre>`;
    } catch (_) { $("tab-output").innerHTML = `<div class="empty">This agent has not produced an output yet.</div>`; }
  }

  $("grid").addEventListener("click", (e) => {
    const card = e.target.closest(".agent-card");
    if (!card) return;
    selected = card.dataset.id;
    const url = new URL(location.href); url.searchParams.set("agent", selected); history.replaceState(null, "", url);
    loadGrid();
  });
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    ["logs", "runs", "output"].forEach((k) => $(`tab-${k}`).classList.toggle("hidden", k !== t.dataset.tab));
  }));

  projectPicker($("picker"), async (id) => {
    pid = id; renderSidebar("agents");
    new LiveSocket(pid).on((e) => {
      if (e.agent_id || (e.event_type || "").startsWith("workflow.")) { clearTimeout(timer); timer = setTimeout(() => loadGrid().catch(() => {}), 400); }
    });
    await loadGrid();
  }).catch((err) => toast(err.message, "error"));
})();
