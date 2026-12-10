/* Settings page. API keys are write-only: we only ever display the server-provided mask. */
(function () {
  "use strict";
  const { api, toast, escapeHtml, renderSidebar, LiveSocket } = window.DF;
  renderSidebar("settings");
  new LiveSocket();

  const $ = (id) => document.getElementById(id);
  let current = null;

  function sourceLabel(p) {
    if (!p.configured) return "No key configured";
    return `Key ${escapeHtml(p.key_preview)} · from ${p.key_source === "settings" ? "Settings" : ".env"}`;
  }

  function render(s) {
    current = s;
    $("providers").innerHTML = s.providers.map((p) => `
      <div class="provider" data-provider="${p.id}">
        <div><div class="name">${escapeHtml(p.label)}</div><div class="key-state">${sourceLabel(p)}</div></div>
        <input class="input" type="password" autocomplete="off" spellcheck="false" data-role="key"
               placeholder="${p.configured ? "Enter a new key to replace" : "Paste API key"}">
        <input class="input mono" data-role="model" value="${escapeHtml(p.model)}" aria-label="${escapeHtml(p.label)} model">
        <div class="row">
          <button class="btn" data-role="test" ${p.configured ? "" : "disabled"}>Test</button>
          ${p.key_source === "settings" ? '<button class="btn btn-danger" data-role="clear" title="Remove key saved in Settings">Remove</button>' : ""}
        </div>
      </div>`).join("");

    $("default_provider").innerHTML = s.providers.map((p) =>
      `<option value="${p.id}" ${p.id === s.default_provider ? "selected" : ""}>${escapeHtml(p.label)}</option>`).join("");
    $("default_language").value = s.default_language;
    $("default_database").value = s.default_database;
    $("agent-config").innerHTML = s.agents.map((a) => `
      <div class="agent-chip"><label class="row" style="flex:1"><input type="checkbox" data-agent="${a.id}" ${a.enabled ? "checked" : ""}
        ${a.optional ? "" : "disabled"}> <b>${escapeHtml(a.name)}</b> <span class="muted" style="font-size:12px">${escapeHtml(a.description)}</span></label>
        <span class="phase">${a.optional ? "optional" : "required"}${a.implemented ? "" : " · not implemented"}</span></div>`).join("");
    $("max_parallel_agents").value = s.max_parallel_agents;
    $("max_debug_retries").value = s.max_debug_retries;
    $("execution_timeout_seconds").value = s.execution_timeout_seconds;
  }

  function collect() {
    const api_keys = {}, models = {};
    document.querySelectorAll(".provider").forEach((row) => {
      const id = row.dataset.provider;
      const key = row.querySelector('[data-role="key"]').value.trim();
      const model = row.querySelector('[data-role="model"]').value.trim();
      if (key) api_keys[id] = key;
      const before = current.providers.find((p) => p.id === id);
      if (model && model !== before.model) models[id] = model;
    });
    const body = {
      default_provider: $("default_provider").value,
      default_language: $("default_language").value,
      default_database: $("default_database").value,
      max_parallel_agents: Number($("max_parallel_agents").value),
      max_debug_retries: Number($("max_debug_retries").value),
      execution_timeout_seconds: Number($("execution_timeout_seconds").value),
      disabled_agents: [...document.querySelectorAll("[data-agent]")].filter((c) => !c.checked && !c.disabled).map((c) => c.dataset.agent),
    };
    if (Object.keys(api_keys).length) body.api_keys = api_keys;
    if (Object.keys(models).length) body.models = models;
    return body;
  }

  $("save").addEventListener("click", async () => {
    $("save").disabled = true;
    try {
      render(await api("/api/settings", { method: "PUT", body: collect() }));
      toast("Settings saved.", "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      $("save").disabled = false;
    }
  });

  $("providers").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const row = btn.closest(".provider");
    const provider = row.dataset.provider;
    if (btn.dataset.role === "clear") {
      if (!confirm("Remove the API key saved in Settings for this provider?")) return;
      try { render(await api("/api/settings", { method: "PUT", body: { api_keys: { [provider]: "" } } })); toast("Key removed.", "success"); }
      catch (err) { toast(err.message, "error"); }
      return;
    }
    if (btn.dataset.role === "test") {
      btn.disabled = true; btn.textContent = "Testing…";
      try {
        const r = await api("/api/settings/test-llm", { method: "POST", body: { provider, model: row.querySelector('[data-role="model"]').value.trim() || null } });
        toast(`${r.provider}/${r.model} replied in ${r.latency_ms} ms (${r.input_tokens ?? "?"} in / ${r.output_tokens ?? "?"} out tokens).`, "success", 7000);
      } catch (err) {
        toast(`Test failed: ${err.message}`, "error", 8000);
      } finally {
        btn.disabled = false; btn.textContent = "Test";
      }
    }
  });

  api("/api/settings").then(render).catch((err) => toast(`Could not load settings: ${err.message}`, "error"));
})();
