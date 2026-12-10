/* Code workspace: file explorer, read-only viewer, history, review findings, versions. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, renderSidebar, LiveSocket, projectPicker, timeAgo } = window.DF;
  const $ = (id) => document.getElementById(id);
  let pid = null, current = null, review = null;
  renderSidebar("code");

  function buildTree(paths) {
    const root = {};
    paths.forEach((p) => { let n = root; p.split("/").forEach((part, i, arr) => { n = n[part] = n[part] || (i === arr.length - 1 ? null : {}); }); });
    const render = (node, prefix) => Object.keys(node).sort((a, b) => (node[a] === null) - (node[b] === null) || a.localeCompare(b)).map((k) =>
      node[k] === null ? `<a class="file" data-path="${escapeHtml(prefix + k)}" title="${escapeHtml(prefix + k)}">${escapeHtml(k)}</a>`
        : `<details ${prefix === "" ? "open" : ""}><summary>${escapeHtml(k)}</summary>${render(node[k], prefix + k + "/")}</details>`).join("");
    return render(root, "");
  }

  async function loadTree() {
    const files = (await api(`/api/projects/${pid}/files`)).filter((f) => f.type === "file").map((f) => f.path);
    $("file-count").textContent = `${files.length} files`;
    $("tree").innerHTML = files.length ? buildTree(files) : `<div class="empty">No files generated yet.</div>`;
    const want = new URLSearchParams(location.search).get("file") || current;
    if (want && files.includes(want)) openFile(want);
  }

  async function openFile(path) {
    current = path;
    document.querySelectorAll(".tree .file").forEach((f) => {
      f.classList.toggle("active", f.dataset.path === path);
      if (f.dataset.path === path) for (let d = f.parentElement; d && d.id !== "tree"; d = d.parentElement) if (d.tagName === "DETAILS") d.open = true;
    });
    const [file, history] = await Promise.all([api(`/api/projects/${pid}/files/content?path=${encodeURIComponent(path)}`),
                                               api(`/api/projects/${pid}/files/history?path=${encodeURIComponent(path)}`)]);
    const flagged = new Map(((review && review.findings) || []).filter((f) => f.file === path && f.line).map((f) => [f.line, f]));
    const editable = /^(frontend\/|backend\/app\/)/.test(path) && !/models\.py$|database\.py$/.test(path);
    $("tab-view").innerHTML = `<div class="row" style="margin-bottom:8px"><b class="mono">${escapeHtml(path)}</b><span class="spacer"></span>
        <span class="muted" style="font-size:12px">${file.size} bytes · v${history.length ? history[history.length - 1].version : 1} · read-only</span></div>
      <pre class="code">${file.content.split("\n").map((l, i) => `<span class="l${flagged.has(i + 1) ? " flag" : ""}" ${flagged.has(i + 1) ? `title="${escapeHtml(flagged.get(i + 1).message)}"` : ""}>${escapeHtml(l) || " "}</span>`).join("")}</pre>
      ${editable ? `<form id="regen" class="row" style="margin-top:10px"><input class="input" id="regen-text" placeholder="Ask the owning agent to change this file, e.g. 'show a confirmation before deleting'">
        <button class="btn btn-primary" type="submit">Request change</button></form>` : ""}`;
    $("tab-history").innerHTML = history.length ? `<table class="table"><tr><th>Version</th><th>Agent</th><th>Change</th><th>When</th></tr>${history.slice().reverse().map((h) =>
      `<tr><td>v${h.version}${h.deleted ? " (deleted)" : ""}</td><td>${escapeHtml(h.agent || "system")}</td><td>${escapeHtml(h.summary || "")}</td><td>${timeAgo(h.created_at)}</td></tr>`).join("")}</table>`
      : `<div class="empty">No recorded history.</div>`;
    const form = $("regen");
    if (form) form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = $("regen-text").value.trim();
      if (text.length < 3) return;
      toast("The agent is updating the file…");
      try {
        const r = await api(`/api/projects/${pid}/files/regenerate`, { method: "POST", body: { path, instructions: text } });
        toast(r.status === "applied" ? "File updated and validated." : `Updated with issues: ${(r.result.issues || []).join("; ")}`, r.status === "applied" ? "success" : "error", 7000);
        openFile(path);
      } catch (err) { toast(err.message, "error"); }
    });
  }

  function renderReview() {
    if (!review) { $("tab-review").innerHTML = `<div class="empty">The Code Review agent has not run yet.</div>`; return; }
    $("tab-review").innerHTML = `<p><b>Score ${review.score}/100</b> · ${review.files_reviewed} files · ${escapeHtml(review.summary)}</p>
      <table class="table"><tr><th>Severity</th><th>Location</th><th>Finding</th></tr>${review.findings.map((f) =>
        `<tr><td><span class="sev ${f.severity}">${f.severity}</span><div class="faint" style="font-size:11px">${escapeHtml(f.source)}</div></td>
        <td class="mono"><a href="#" data-goto="${escapeHtml(f.file)}">${escapeHtml(f.file)}${f.line ? ":" + f.line : ""}</a></td>
        <td>${escapeHtml(f.message)}${f.suggestion ? `<div class="muted" style="font-size:12px">${escapeHtml(f.suggestion)}</div>` : ""}</td></tr>`).join("")}</table>`;
  }

  async function loadVersions() {
    const versions = await api(`/api/projects/${pid}/versions`);
    $("tab-versions").innerHTML = versions.length ? `<table class="table"><tr><th>Version</th><th>Checkpoint</th><th>Files</th><th>When</th><th></th></tr>${versions.slice().reverse().map((v) =>
      `<tr><td>v${v.number}</td><td>${escapeHtml(v.label)}</td><td>${v.files}</td><td>${timeAgo(v.created_at)}</td>
       <td><a class="btn" href="/api/projects/${pid}/versions/${v.number}/download">Download</a> <button class="btn" data-restore="${v.number}">Restore</button></td></tr>`).join("")}</table>`
      : `<div class="empty">No checkpoints yet.</div>`;
  }

  document.addEventListener("click", async (e) => {
    const file = e.target.closest(".tree .file");
    if (file) { openFile(file.dataset.path); switchTab("view"); return; }
    const go = e.target.dataset && e.target.dataset.goto;
    if (go) { e.preventDefault(); openFile(go); switchTab("view"); return; }
    const restore = e.target.dataset && e.target.dataset.restore;
    if (restore && confirm(`Restore version ${restore}? The current state is checkpointed first, so this can be undone.`)) {
      try { const r = await api(`/api/projects/${pid}/versions/${restore}/restore?confirm=true`, { method: "POST" });
        toast(`Restored v${restore}; previous state saved as v${r.safety_checkpoint}.`, "success"); loadTree(); loadVersions(); }
      catch (err) { toast(err.message, "error"); }
    }
  });
  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x.dataset.tab === name));
    ["view", "history", "review", "versions"].forEach((k) => $(`tab-${k}`).classList.toggle("hidden", k !== name));
  }
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));

  projectPicker($("picker"), async (id) => {
    pid = id; renderSidebar("code");
    $("download").href = `/api/projects/${pid}/download`;
    try { review = await api(`/api/projects/${pid}/agents/code_review/output`); } catch (_) { review = null; }
    renderReview();
    new LiveSocket(pid).on((e) => { if (/^(file|change|version)\./.test(e.event_type || "")) { loadTree(); loadVersions(); } });
    await Promise.all([loadTree(), loadVersions()]);
  }).catch((err) => toast(err.message, "error"));
})();
