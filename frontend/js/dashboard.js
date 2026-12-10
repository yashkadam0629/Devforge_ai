/* Main dashboard: real data from /api/system/status, /api/projects, /api/agents, /api/activity. */
(function () {
  "use strict";
  const { api, escapeHtml, timeAgo, clock, renderSidebar, LiveSocket, toast } = window.DF;
  renderSidebar("dashboard");

  const $ = (id) => document.getElementById(id);
  const STATUS_LABEL = { draft: "Draft", running: "Running", paused: "Paused", awaiting_approval: "Awaiting approval", completed: "Completed", failed: "Failed" };

  async function loadStatus() {
    const s = await api("/api/system/status");
    $("stat-total").textContent = s.projects.total;
    $("stat-active").textContent = s.projects.active;
    $("stat-completed").textContent = s.projects.completed;
    $("stat-failed").textContent = s.projects.failed;

    const configured = Object.entries(s.llm_providers).filter(([, p]) => p.configured).map(([n]) => n);
    $("llm-hint").innerHTML = configured.length
      ? `LLM ready: ${configured.map(escapeHtml).join(", ")}`
      : `No LLM key configured yet — <a href="settings.html" style="color:var(--primary)">add one in Settings</a>`;

    const usage = s.llm_usage;
    const rows = [
      ["API", "ok", "Online"],
      ["Database", s.database === "ok" ? "ok" : "failed", s.database === "ok" ? "Connected" : "Error"],
      ["LLM providers", configured.length ? "ok" : "off", `${configured.length} of 4 configured`],
      ["Agents implemented", s.agents.implemented ? "ok" : "off", `${s.agents.implemented} of ${s.agents.total}`],
      ["LLM calls", "off", `${usage.calls} calls · ${usage.input_tokens + usage.output_tokens} tokens`],
    ];
    $("system").innerHTML = rows.map(([k, cls, v]) =>
      `<div class="list-item"><div class="grow">${escapeHtml(k)}</div><span class="badge ${cls}">${escapeHtml(v)}</span></div>`).join("");
  }

  async function loadProjects() {
    const projects = await api("/api/projects?limit=8");
    $("projects-count").textContent = projects.length ? `${projects.length} shown` : "";
    if (!projects.length) {
      $("projects").innerHTML = `<div class="empty">No projects yet.<br><a class="btn btn-primary" href="new_project.html">Create your first project</a></div>`;
      return;
    }
    $("projects").innerHTML = projects.map((p) => `
      <a class="list-item" href="workspace.html?project=${encodeURIComponent(p.id)}">
        <div class="grow">
          <div class="title">${escapeHtml(p.name)}</div>
          <div class="sub">${escapeHtml(p.description)}</div>
        </div>
        <span class="faint" style="font-size:12px">${escapeHtml(p.llm_provider)}</span>
        <span class="badge ${p.status}">${STATUS_LABEL[p.status] || p.status}</span>
        <span class="faint" style="font-size:12px;width:64px;text-align:right">${timeAgo(p.created_at)}</span>
      </a>`).join("");
  }

  async function loadAgents() {
    const agents = await api("/api/agents");
    const done = agents.filter((a) => a.implemented).length;
    $("agents-count").textContent = `${done}/${agents.length} implemented`;
    $("agents").innerHTML = agents.map((a) => `
      <div class="agent-chip" title="${escapeHtml(a.description)}">
        <span class="dot ${a.implemented ? "success" : ""}"></span>${escapeHtml(a.name)}
        <span class="phase">${a.implemented ? "ready" : "phase " + a.phase}</span>
      </div>`).join("");
  }

  function feedLine(e) {
    const level = e.level || "info";
    return `<div class="feed-line ${escapeHtml(level)}"><span class="feed-time">${e.created_at ? clock(e.created_at) : ""}</span>
      <span><span class="feed-type">${escapeHtml(e.event_type)}</span>${escapeHtml(e.message)}</span></div>`;
  }

  async function loadActivity() {
    const events = await api("/api/activity?limit=30");
    $("feed").innerHTML = events.length ? events.map(feedLine).join("") : `<div class="empty">No activity yet.</div>`;
  }

  function onLiveEvent(e) {
    if (!e.event_type || e.event_type.startsWith("ws.")) return;
    const feed = $("feed");
    if (feed.querySelector(".empty")) feed.innerHTML = "";
    feed.insertAdjacentHTML("afterbegin", feedLine(e));
    if (e.event_type.startsWith("project.") || e.event_type.startsWith("settings.")) {
      loadStatus().catch(() => {});
      loadProjects().catch(() => {});
    }
  }

  Promise.all([loadStatus(), loadProjects(), loadAgents(), loadActivity()])
    .catch((err) => toast(`Could not load dashboard: ${err.message}`, "error"));
  new LiveSocket().on(onLiveEvent);
})();
