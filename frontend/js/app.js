/* DevForge AI – shared client utilities (vanilla JS, no framework) */
(function () {
  "use strict";

  const ICONS = {
    dashboard: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>',
    plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 5v14M5 12h14"/></svg>',
    workspace: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 6h16M4 12h10M4 18h6"/></svg>',
    agents: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="8" cy="8" r="3"/><circle cx="17" cy="9" r="2.5"/><path d="M3 20c0-3 2.5-5 5-5s5 2 5 5M14 20c0-2 1.5-4 3.5-4S21 18 21 20"/></svg>',
    code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m9 8-4 4 4 4M15 8l4 4-4 4"/></svg>',
    tests: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3"/></svg>',
    deploy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3v12M7 8l5-5 5 5M5 21h14"/></svg>',
    settings: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>',
  };

  // Pages that exist now link normally; later-phase pages are shown but disabled (no fake UI).
  const NAV = [
    { section: "Overview" },
    { id: "dashboard", label: "Dashboard", href: "dashboard.html", icon: "dashboard" },
    { id: "new_project", label: "New Project", href: "new_project.html", icon: "plus" },
    { section: "Development" },
    { id: "workspace", label: "Live Workspace", href: "workspace.html", icon: "workspace", project: true },
    { id: "agents", label: "Agent Monitoring", href: "agents.html", icon: "agents", project: true },
    { id: "code", label: "Code Workspace", href: "code.html", icon: "code", project: true },
    { id: "testing", label: "Testing", href: "testing.html", icon: "tests", project: true },
    { id: "deployment", label: "Deployment", href: "deployment.html", icon: "deploy", project: true },
    { section: "System" },
    { id: "settings", label: "Settings", href: "settings.html", icon: "settings" },
  ];

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function renderSidebar(activeId) {
    const el = document.getElementById("sidebar");
    if (!el) return;
    const items = NAV.map((n) => {
      if (n.section) return `<div class="nav-label">${n.section}</div>`;
      const icon = ICONS[n.icon] || "";
      if (!n.href) return `<span class="nav-disabled" title="Arrives in Phase ${n.phase}">${icon}${n.label}<span class="phase-tag">P${n.phase}</span></span>`;
      const pid = currentProjectId();
      const href = n.project && pid ? `${n.href}?project=${encodeURIComponent(pid)}` : n.href;
      return `<a href="${href}" class="${n.id === activeId ? "active" : ""}">${icon}${n.label}</a>`;
    }).join("");
    el.innerHTML = `
      <a class="brand" href="dashboard.html"><div class="brand-mark">DF</div><div class="brand-name">DevForge <span>AI</span></div></a>
      <nav class="nav">${items}</nav>
      <div class="sidebar-footer"><div class="row"><span class="dot" id="ws-dot"></span><span id="ws-label">Connecting…</span></div></div>`;
  }

  class ApiError extends Error {
    constructor(status, body) {
      super((body && body.message) || `Request failed (${status})`);
      this.status = status;
      this.body = body || {};
    }
  }

  async function api(path, { method = "GET", body, signal } = {}) {
    const res = await fetch(path, {
      method,
      signal,
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (res.status === 204) return null;
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON */ }
    if (!res.ok) throw new ApiError(res.status, data);
    return data;
  }

  function toast(message, type = "info", ms = 4000) {
    let host = document.querySelector(".toasts");
    if (!host) { host = document.createElement("div"); host.className = "toasts"; document.body.appendChild(host); }
    const t = document.createElement("div");
    t.className = `toast ${type}`;
    t.textContent = message;
    host.appendChild(t);
    setTimeout(() => t.remove(), ms);
  }

  function timeAgo(iso) {
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    return `${Math.floor(s / 86400)}d ago`;
  }

  function clock(iso) {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  }

  // ---- project selection (shared by all project pages) ----
  function currentProjectId() {
    const fromUrl = new URLSearchParams(location.search).get("project");
    if (fromUrl) { try { localStorage.setItem("df:lastProject", fromUrl); } catch (_) {} return fromUrl; }
    try { return localStorage.getItem("df:lastProject"); } catch (_) { return null; }
  }

  async function projectPicker(container, onSelect) {
    const projects = await api("/api/projects?limit=200");
    if (!projects.length) {
      container.innerHTML = `<div class="empty">No projects yet. <a class="btn btn-primary" href="new_project.html">Create one</a></div>`;
      return null;
    }
    let pid = currentProjectId();
    if (!projects.some((p) => p.id === pid)) pid = projects[0].id;
    container.innerHTML = `<select class="select" id="project-select" aria-label="Project">${projects.map((p) =>
      `<option value="${p.id}" ${p.id === pid ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")}</select>`;
    container.querySelector("select").addEventListener("change", (e) => {
      const url = new URL(location.href); url.searchParams.set("project", e.target.value);
      location.href = url.toString();
    });
    try { localStorage.setItem("df:lastProject", pid); } catch (_) {}
    if (!new URLSearchParams(location.search).get("project")) history.replaceState(null, "", `?project=${pid}`);
    await onSelect(pid, projects.find((p) => p.id === pid));
    return pid;
  }

  const STATUS = {
    pending: ["Waiting", ""], waiting: ["Waiting", ""], running: ["Working", "running"], completed: ["Completed", "completed"],
    failed: ["Failed", "failed"], blocked: ["Blocked", "failed"], awaiting_approval: ["Needs you", "awaiting_approval"],
    draft: ["Draft", "draft"], paused: ["Paused", "paused"],
  };
  function statusBadge(status) {
    const [label, cls] = STATUS[status] || [status, ""];
    return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
  }
  function fmtMs(ms) {
    if (ms == null) return "–";
    return ms < 1000 ? `${ms} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`;
  }
  function fmtNum(n) { return n == null ? "–" : Number(n).toLocaleString(); }

  window.DF = { api, ApiError, toast, escapeHtml, timeAgo, clock, renderSidebar, currentProjectId, projectPicker,
                statusBadge, fmtMs, fmtNum };
})();
