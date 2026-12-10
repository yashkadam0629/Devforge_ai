/* Deployment dashboard: readiness, build/config status, two-step confirmed deployments, history. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, renderSidebar, LiveSocket, projectPicker, timeAgo } = window.DF;
  const $ = (id) => document.getElementById(id);
  let pid = null, providers = [];
  renderSidebar("deployment");

  async function load() {
    const data = await api(`/api/projects/${pid}/deployment`);
    const r = data.report;
    providers = data.providers;
    $("d-ready").innerHTML = r ? (r.ready ? '<span class="badge completed">Ready</span>' : '<span class="badge failed">Not ready</span>') : '<span class="badge">Not prepared</span>';
    $("d-build").textContent = r ? r.build_verified : "–";
    const cfg = r && r.checks.find((c) => c.name === "Configuration");
    $("d-config").innerHTML = cfg ? (cfg.ok ? "Valid" : `<span class="sev high">Invalid</span>`) : "–";
    const last = data.history[0];
    $("d-last").textContent = last ? `${last.provider}: ${last.status.replace("_", " ")}` : "None yet";
    $("checks").innerHTML = r ? r.checks.map((c) => `<div class="list-item"><span class="dot ${c.ok ? "success" : "danger"}"></span>
      <div class="grow"><div class="title">${escapeHtml(c.name)}</div><div class="sub">${escapeHtml(c.detail)}</div></div></div>`).join("")
      : `<div class="empty">The Deployment agent has not run for this project yet.</div>`;
    $("files").innerHTML = r ? r.files.map((f) => `<a class="list-item" href="code.html?project=${pid}&file=${encodeURIComponent(f.path)}">
      <div class="grow mono" style="font-size:12.5px">${escapeHtml(f.path)}</div><span class="faint" style="font-size:12px">${f.size_bytes} B</span></a>`).join("") : "";
    $("provider").innerHTML = providers.map((p) => `<option value="${p.id}">${escapeHtml(p.label)}${p.available ? "" : " (unavailable)"}</option>`).join("");
    updateHint();
    $("deploy").disabled = !(r && r.ready);
    $("history").innerHTML = data.history.length ? `<table class="table"><tr><th>When</th><th>Provider</th><th>Status</th><th>Log</th></tr>${data.history.map((h) =>
      `<tr><td>${timeAgo(h.created_at)}</td><td>${escapeHtml(h.provider)}</td>
       <td><span class="badge ${h.status === "deployed" ? "completed" : ["failed", "rejected"].includes(h.status) ? "failed" : h.status === "awaiting_approval" ? "awaiting_approval" : "running"}">${escapeHtml(h.status.replace("_", " "))}</span></td>
       <td><details><summary class="muted">show</summary><div class="msg">${escapeHtml(h.logs || "")}</div></details></td></tr>`).join("")}</table>`
      : `<div class="empty">No deployments yet.</div>`;
  }
  function updateHint() {
    const p = providers.find((x) => x.id === $("provider").value);
    $("provider-hint").textContent = p ? `Requires: ${p.requirement}` : "";
  }
  $("provider").addEventListener("change", updateHint);

  $("deploy").onclick = async () => {
    try {
      const plan = await api(`/api/projects/${pid}/deploy`, { method: "POST", body: { provider: $("provider").value } });
      $("confirm").classList.remove("hidden");
      $("confirm").innerHTML = `<div class="card approval" style="box-shadow:none"><b>Confirm deployment to ${escapeHtml(plan.provider)}</b>
        ${plan.warning ? `<p class="sev high" style="text-transform:none">${escapeHtml(plan.warning)}</p>` : ""}
        ${plan.plan.length ? `<p class="muted" style="font-size:12px">These commands will run:</p><pre class="msg">${plan.plan.map(escapeHtml).join("\n")}</pre>` : "<p class='muted'>Render deploys from your Git repository using deployment/render.yaml.</p>"}
        <div class="row" style="margin-top:10px"><button class="btn btn-primary" id="yes">Confirm and deploy</button><button class="btn" id="no">Cancel</button></div></div>`;
      $("yes").onclick = async () => {
        try { await api(`/api/projects/${pid}/deployments/${plan.id}/approve?confirm=true`, { method: "POST" }); toast("Deployment started.", "success"); }
        catch (err) { toast(err.message, "error"); }
        $("confirm").classList.add("hidden"); load();
      };
      $("no").onclick = async () => { await api(`/api/projects/${pid}/deployments/${plan.id}/reject`, { method: "POST" }); $("confirm").classList.add("hidden"); load(); };
      load();
    } catch (err) { toast(err.message, "error", 8000); }
  };

  projectPicker($("picker"), async (id) => {
    pid = id; renderSidebar("deployment");
    new LiveSocket(pid).on((e) => { if (/^(deployment|agent|workflow)\./.test(e.event_type || "")) load().catch(() => {}); });
    await load();
  }).catch((err) => toast(err.message, "error"));
})();
