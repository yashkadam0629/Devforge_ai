/* Live Development Workspace: workflow DAG, controls, approvals, live log, changes, usage. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, clock, renderSidebar, LiveSocket, projectPicker, statusBadge, fmtNum } = window.DF;
  const $ = (id) => document.getElementById(id);
  let pid = null;
  let workflow = null;
  let reloadTimer = null;

  renderSidebar("workspace");

  // ---------------------------------------------------------------- data
  async function load() {
    const [project, wf] = await Promise.all([api(`/api/projects/${pid}`), api(`/api/projects/${pid}/workflow`)]);
    workflow = wf;
    $("p-name").textContent = project.name;
    $("p-desc").textContent = project.description;
    $("p-status").innerHTML = statusBadge(project.status);
    $("btn-download").href = `/api/projects/${pid}/download`;
    renderStats(wf);
    renderControls(project, wf);
    renderDag(wf.nodes);
    renderApproval(wf.nodes);
  }

  function scheduleReload() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(() => { load().catch(() => {}); loadUsage().catch(() => {}); loadChanges().catch(() => {}); }, 250);
  }

  function renderStats(wf) {
    const nodes = wf.nodes;
    const done = nodes.filter((n) => n.status === "completed").length;
    const failed = nodes.filter((n) => ["failed", "blocked"].includes(n.status)).length;
    const running = nodes.filter((n) => n.status === "running");
    $("s-progress").textContent = `${Math.round(wf.progress)}%`;
    $("s-bar").style.width = `${wf.progress}%`;
    $("s-active").textContent = running.map((n) => n.name).join(", ") || (wf.active ? "Scheduling…" : "None");
    $("s-stage").textContent = wf.current_stage || "";
    $("s-done").textContent = nodes.length ? `${done}/${nodes.length}` : "–";
    $("s-pending").textContent = nodes.length ? `${nodes.length - done - failed} / ${failed}` : "–";
  }

  function renderControls(project, wf) {
    const has = wf.nodes.length > 0;
    const show = (id, on) => $(id).classList.toggle("hidden", !on);
    show("btn-start", !has && !wf.active);
    show("btn-pause", wf.active);
    show("btn-resume", has && !wf.active && ["paused", "failed"].includes(project.status));
    show("btn-restart", has && !wf.active && project.status !== "awaiting_approval");
  }

  // ---------------------------------------------------------------- DAG
  function depthOf(nodes) {
    const byId = Object.fromEntries(nodes.map((n) => [n.agent_id, n]));
    const memo = {};
    const depth = (id, seen = new Set()) => {
      if (memo[id] != null) return memo[id];
      if (seen.has(id) || !byId[id]) return 0;
      seen.add(id);
      const parents = byId[id].depends_on.concat(byId[id].waits_for || []);
      memo[id] = parents.length ? 1 + Math.max(...parents.map((d) => depth(d, seen))) : 0;
      return memo[id];
    };
    nodes.forEach((n) => depth(n.agent_id));
    return memo;
  }

  function renderDag(nodes) {
    const wrap = $("dag-wrap");
    if (!nodes.length) { wrap.innerHTML = `<div class="empty">The workflow has not started yet.</div>`; return; }
    const depth = depthOf(nodes);
    const cols = [];
    nodes.forEach((n) => { (cols[depth[n.agent_id]] = cols[depth[n.agent_id]] || []).push(n); });
    wrap.innerHTML = `<div class="dag" id="dag">${cols.map((col) => `<div class="dag-col">${col.map((n) => `
      <a class="dag-node ${n.status}" id="node-${n.agent_id}" href="agents.html?project=${pid}&agent=${n.agent_id}"
         title="${escapeHtml(n.error || (n.result && n.result.summary) || "")}">
        <div class="n-name"><span class="dot ${n.status === "running" ? "running" : n.status === "completed" ? "success" : ["failed", "blocked"].includes(n.status) ? "danger" : n.status === "awaiting_approval" ? "warning" : ""}"></span>${escapeHtml(n.name)}</div>
        <div class="n-meta">${statusBadge(n.status)}${n.attempts > 1 ? ` · attempt ${n.attempts}` : ""}</div>
      </a>`).join("")}</div>`).join("")}<svg class="dag-edges" id="edges"></svg></div>`;
    requestAnimationFrame(() => drawEdges(nodes));
  }

  function drawEdges(nodes) {
    const dag = $("dag"), svg = $("edges");
    if (!dag || !svg) return;
    const box = dag.getBoundingClientRect();
    svg.setAttribute("width", dag.scrollWidth); svg.setAttribute("height", dag.scrollHeight);
    const pos = (id) => { const r = $(`node-${id}`).getBoundingClientRect(); return { l: r.left - box.left, r: r.right - box.left, y: r.top - box.top + r.height / 2 }; };
    const status = Object.fromEntries(nodes.map((n) => [n.agent_id, n.status]));
    const edge = (d, n, soft) => {
      const a = pos(d), b = pos(n.agent_id), mid = (a.r + b.l) / 2;
      return `<path class="${status[d] === "completed" ? "done" : ""}${soft ? " soft" : ""}" d="M${a.r},${a.y} C${mid},${a.y} ${mid},${b.y} ${b.l},${b.y}"/>`;
    };
    svg.innerHTML = nodes.flatMap((n) => n.depends_on.filter((d) => $(`node-${d}`)).map((d) => edge(d, n, false))
      .concat((n.waits_for || []).filter((d) => $(`node-${d}`)).map((d) => edge(d, n, true)))).join("");
  }
  window.addEventListener("resize", () => workflow && drawEdges(workflow.nodes));

  // ---------------------------------------------------------------- approvals
  function renderApproval(nodes) {
    const box = $("approval");
    const node = nodes.find((n) => n.status === "awaiting_approval");
    if (!node) { box.classList.add("hidden"); box.innerHTML = ""; return; }
    const a = (node.result && node.result.approval) || {};
    box.classList.remove("hidden");
    let body = "";
    if (a.type === "clarifications") {
      body = `<form id="ap-form">${(a.questions || []).map((q, i) => `
        <div class="question"><label for="q${i}"><b>${escapeHtml(q.question)}</b></label>
          <div class="why">${escapeHtml(q.why_it_matters)}</div>
          <textarea class="textarea" style="min-height:56px" id="q${i}" data-q="${escapeHtml(q.question)}"
            placeholder="Leave empty to use: ${escapeHtml(q.default_assumption)}"></textarea></div>`).join("")}
        <button class="btn btn-primary" type="submit">Send answers and continue</button></form>`;
    } else if (a.type === "architecture") {
      const s = a.summary || {};
      body = `<p>${escapeHtml(s.overview || "")}</p><dl class="kv"><dt>Modules</dt><dd>${escapeHtml((s.modules || []).join(", "))}</dd>
        <dt>Endpoints</dt><dd class="mono" style="font-size:12px">${(s.endpoints || []).map(escapeHtml).join("<br>")}</dd></dl>
        <textarea class="textarea" id="ap-comment" style="min-height:56px;margin-top:12px" placeholder="Feedback if you reject (the architect will redo the design)"></textarea>
        <div class="row" style="margin-top:10px"><button class="btn btn-primary" id="ap-yes">Approve architecture</button><button class="btn btn-danger" id="ap-no">Reject with feedback</button></div>`;
    } else if (a.type === "sandbox_host") {
      body = `<p>${escapeHtml(a.message || "")}</p>
        <div class="row"><button class="btn btn-primary" id="ap-yes">Allow execution for this project</button><button class="btn btn-danger" id="ap-no">Decline (tests will not run)</button></div>`;
    } else {
      body = `<p>${escapeHtml(a.message || "Approval needed.")}</p><div class="row"><button class="btn btn-primary" id="ap-yes">Approve</button><button class="btn btn-danger" id="ap-no">Reject</button></div>`;
    }
    box.innerHTML = `<div class="card-header"><h2>${escapeHtml(node.name)} Agent needs your input</h2></div>${body}`;
    const send = async (payload) => {
      try { await api(`/api/projects/${pid}/approvals/${node.task_id}`, { method: "POST", body: payload }); toast("Sent — the workflow continues.", "success"); scheduleReload(); }
      catch (err) { toast(err.message, "error"); }
    };
    const form = $("ap-form");
    if (form) form.addEventListener("submit", (e) => {
      e.preventDefault();
      send({ approved: true, answers: [...form.querySelectorAll("textarea")].map((t) => ({ question: t.dataset.q, answer: t.value.trim() })) });
    });
    if ($("ap-yes")) $("ap-yes").onclick = () => send({ approved: true });
    if ($("ap-no")) $("ap-no").onclick = () => send({ approved: false, comment: ($("ap-comment") || {}).value || null });
  }

  // ---------------------------------------------------------------- controls
  async function control(path, body) {
    try { await api(`/api/projects/${pid}/${path}`, { method: "POST", body }); scheduleReload(); }
    catch (err) { toast(err.message, "error"); }
  }
  $("btn-start").onclick = () => control("start", { wait_for_clarifications: true });
  $("btn-pause").onclick = () => control("pause");
  $("btn-resume").onclick = () => control("resume");
  $("btn-restart").onclick = () => { if (confirm("Re-run every agent from the beginning? Files are versioned, so nothing is lost.")) control("start", { restart: true }); };

  // ---------------------------------------------------------------- log
  let logCount = 0;
  function logLine(e) {
    return `<div class="feed-line ${escapeHtml(e.level || "info")}"><span class="feed-time">${e.created_at ? clock(e.created_at) : ""}</span>
      <span class="agent">${escapeHtml(e.agent_id || "system")}</span><span><span class="feed-type">${escapeHtml(e.event_type)}</span>${escapeHtml(e.message)}</span></div>`;
  }
  async function loadLog() {
    const events = await api(`/api/projects/${pid}/logs?limit=200`);
    logCount = events.length;
    $("log").innerHTML = events.length ? events.map(logLine).join("") : `<div class="empty">Waiting for events…</div>`;
    $("log-count").textContent = `${logCount} events`;
  }
  function onEvent(e) {
    if (!e.event_type || e.event_type.startsWith("ws.")) return;
    const log = $("log");
    if (log.querySelector(".empty")) log.innerHTML = "";
    log.insertAdjacentHTML("afterbegin", logLine(e));
    $("log-count").textContent = `${++logCount} events`;
    if (/^(workflow|task|agent|approval|tests|debug|change|version)\./.test(e.event_type)) scheduleReload();
  }

  // ---------------------------------------------------------------- changes & usage
  async function loadChanges() {
    const changes = await api(`/api/projects/${pid}/changes`);
    $("changes").innerHTML = changes.slice(0, 6).map((c) => `
      <div class="list-item"><div class="grow"><div class="title" style="font-size:13px">${escapeHtml(c.request)}</div>
        <div class="sub">${escapeHtml(c.plan.summary)} · ${c.plan.file_changes.length} file(s)${c.plan.database_change ? " + migration" : ""}</div></div>
        ${c.status === "awaiting_approval" ? `<button class="btn" data-apply="${c.id}">Approve</button>` : `<span class="badge ${c.status.startsWith("applied") ? "completed" : c.status === "failed" ? "failed" : "running"}">${escapeHtml(c.status.replace(/_/g, " "))}</span>`}
      </div>`).join("");
  }
  $("changes").addEventListener("click", async (e) => {
    const id = e.target.dataset && e.target.dataset.apply;
    if (!id) return;
    try { await api(`/api/projects/${pid}/changes/${id}/apply?approve=true`, { method: "POST" }); toast("Applying change…", "success"); scheduleReload(); }
    catch (err) { toast(err.message, "error"); }
  });
  $("change-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("change-text").value.trim();
    if (text.length < 5) return toast("Describe the change in a few words.", "error");
    $("change-status").textContent = "Analysing the codebase…";
    try {
      const rec = await api(`/api/projects/${pid}/modify`, { method: "POST", body: { request: text } });
      $("change-status").textContent = rec.status === "awaiting_approval" ? "High-risk change: approve it below." : "Applying…";
      $("change-text").value = "";
      loadChanges();
    } catch (err) { $("change-status").textContent = ""; toast(err.message, "error"); }
  });

  async function loadUsage() {
    const [total, rows] = await Promise.all([api(`/api/projects/${pid}/usage`), api(`/api/projects/${pid}/usage/agents`)]);
    $("usage").innerHTML = `<dl class="kv"><dt>LLM calls</dt><dd>${fmtNum(total.calls)}</dd>
      <dt>Input tokens</dt><dd>${fmtNum(total.input_tokens)}</dd><dt>Output tokens</dt><dd>${fmtNum(total.output_tokens)}</dd>
      <dt>Estimated cost</dt><dd>${total.estimated_cost_usd != null ? "$" + total.estimated_cost_usd : '<span class="muted">not estimated — add prices in llm_pricing.json</span>'}</dd></dl>
      ${rows.length ? `<table class="table" style="margin-top:10px"><tr><th>Agent</th><th>Calls</th><th>Tokens</th></tr>${rows.map((r) =>
        `<tr><td>${escapeHtml(r.agent_id || "-")}</td><td>${r.calls}${r.failed_calls ? ` <span class="sev high">${r.failed_calls} failed</span>` : ""}</td><td>${fmtNum(r.input_tokens + r.output_tokens)}</td></tr>`).join("")}</table>` : ""}`;
  }

  projectPicker($("picker"), async (id) => {
    pid = id;
    renderSidebar("workspace");
    new LiveSocket(pid).on(onEvent);
    await Promise.all([load(), loadLog(), loadChanges(), loadUsage()]);
  }).catch((err) => toast(`Could not load workspace: ${err.message}`, "error"));
})();
