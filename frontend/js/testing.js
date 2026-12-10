/* Testing dashboard: real results, failures with categories, debugging attempts, security findings. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, renderSidebar, LiveSocket, projectPicker, timeAgo, fmtMs } = window.DF;
  const $ = (id) => document.getElementById(id);
  let pid = null, timer = null;
  renderSidebar("testing");

  async function load() {
    const [data, debug] = await Promise.all([api(`/api/projects/${pid}/tests`), api(`/api/projects/${pid}/debug-history`)]);
    const r = data.report;
    $("t-exec").textContent = r ? `Execution: ${r.execution}` : "Tests have not been run for this project yet.";
    $("t-total").textContent = r ? r.total : "–";
    $("t-passed").textContent = r ? r.passed : "–";
    $("t-failed").textContent = r ? `${r.failed} / ${r.errors}` : "–";
    $("t-skipped").textContent = r ? `${r.skipped} · ${r.coverage_percent != null ? r.coverage_percent + "%" : "n/a"}` : "–";
    $("b-found").textContent = r ? r.bugs_identified : "–";
    $("b-fixed").textContent = r ? r.bugs_resolved : "–";
    $("run-id").textContent = r && r.run_id ? `run ${r.run_id.slice(0, 8)}` : "";

    $("results").innerHTML = data.results.length ? `<table class="table"><tr><th>Test</th><th>Result</th><th>Time</th></tr>${data.results
      .sort((a, b) => (a.outcome === "passed") - (b.outcome === "passed"))
      .map((t) => `<tr><td class="mono">${escapeHtml(t.test)}${t.message && t.outcome !== "passed" ? `<div class="msg">${escapeHtml(t.message.slice(0, 1500))}</div>` : ""}</td>
        <td><span class="badge ${t.outcome === "passed" ? "completed" : t.outcome === "skipped" ? "" : "failed"}">${t.outcome}</span>${t.category ? `<div class="faint" style="font-size:11px;margin-top:4px">${escapeHtml(t.category)}</div>` : ""}</td>
        <td>${fmtMs(t.duration_ms)}</td></tr>`).join("")}</table>`
      : `<div class="empty">${r && r.run_id === null ? escapeHtml(r.execution) : "No results yet."}</div>`;

    $("debug").innerHTML = debug.length ? `<table class="table"><tr><th>Attempt</th><th>Outcome</th><th>Root cause / detail</th></tr>${debug.map((d) =>
      `<tr><td>#${d.attempt}<div class="faint" style="font-size:11px">${timeAgo(d.created_at)}</div></td>
       <td><span class="badge ${d.outcome === "fixed" ? "completed" : d.outcome === "escalated" ? "awaiting_approval" : "failed"}">${d.outcome}</span></td>
       <td>${escapeHtml(d.root_cause || "")}${d.file ? `<div class="mono faint" style="font-size:11px">${escapeHtml(d.file)}</div>` : ""}</td></tr>`).join("")}</table>`
      : `<div class="empty">No debugging was needed.</div>`;

    $("history").innerHTML = data.history.length ? `<table class="table"><tr><th>When</th><th>Passed</th><th>Failed</th><th>Errors</th></tr>${data.history.slice(0, 15).map((h) =>
      `<tr><td>${timeAgo(h.created_at)}</td><td>${h.passed}</td><td>${h.failed}</td><td>${h.error}</td></tr>`).join("")}</table>` : `<div class="empty">No runs yet.</div>`;

    const sec = data.security;
    $("s-count").textContent = sec ? sec.findings.length : "–";
    $("s-deps").textContent = sec ? `${sec.dependency_scan.status} · ${sec.dependency_scan.vulnerable.length} vulnerable` : "–";
    $("security").innerHTML = sec ? `<p>${sec.passed ? '<span class="badge completed">passed</span>' : '<span class="badge failed">failed — deployment blocked</span>'} ${escapeHtml(sec.summary)}</p>
      ${sec.findings.length ? `<table class="table"><tr><th>Severity</th><th>Location</th><th>Finding</th></tr>${sec.findings.map((f) =>
        `<tr><td><span class="sev ${f.severity}">${f.severity}</span><div class="faint" style="font-size:11px">${escapeHtml(f.source)}</div></td><td class="mono">${escapeHtml(f.file)}${f.line ? ":" + f.line : ""}</td>
        <td>${escapeHtml(f.message)}${f.suggestion ? `<div class="muted" style="font-size:12px">${escapeHtml(f.suggestion)}</div>` : ""}</td></tr>`).join("")}</table>` : ""}
      ${sec.dependency_scan.note ? `<p class="muted" style="font-size:12px">${escapeHtml(sec.dependency_scan.note)}</p>` : ""}`
      : `<div class="empty">The Security agent has not run yet.</div>`;
  }

  $("rerun").onclick = async () => {
    try { await api(`/api/projects/${pid}/tests/run`, { method: "POST" }); toast("Tests are running…", "success"); }
    catch (err) { toast(err.message, "error"); }
  };

  projectPicker($("picker"), async (id) => {
    pid = id; renderSidebar("testing");
    new LiveSocket(pid).on((e) => { if (/^(tests|debug|agent|workflow)\./.test(e.event_type || "")) { clearTimeout(timer); timer = setTimeout(() => load().catch(() => {}), 400); } });
    await load();
  }).catch((err) => toast(err.message, "error"));
})();
