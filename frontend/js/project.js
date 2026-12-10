/* New-project form: validates client-side, then POST /api/projects. */
(function () {
  "use strict";
  const { api, ApiError, toast, renderSidebar, LiveSocket } = window.DF;
  renderSidebar("new_project");
  new LiveSocket();

  const form = document.getElementById("project-form");
  const submit = document.getElementById("submit");
  const status = document.getElementById("form-status");
  const providerSelect = document.getElementById("llm_provider");

  async function loadProviders() {
    const s = await api("/api/settings");
    providerSelect.innerHTML = s.providers.map((p) =>
      `<option value="${p.id}" ${p.id === s.default_provider ? "selected" : ""}>${p.label}${p.configured ? "" : " (no key)"}</option>`).join("");
    document.getElementById("database_choice").value = s.default_database;
    const update = () => {
      const p = s.providers.find((x) => x.id === providerSelect.value);
      document.getElementById("provider-hint").textContent = p && p.configured ? `Model: ${p.model}` : "Add an API key in Settings before generation runs.";
    };
    providerSelect.addEventListener("change", update);
    update();
  }

  function setError(field, msg) {
    const el = form.querySelector(`[data-error="${field}"]`);
    const input = form.elements[field];
    if (input) input.classList.toggle("invalid", !!msg);
    if (el) { el.textContent = msg || ""; el.classList.toggle("hidden", !msg); }
  }

  function validate(data) {
    let ok = true;
    setError("name"); setError("description");
    if (!data.description || data.description.trim().length < 10) { setError("description", "Please describe the application in at least 10 characters."); ok = false; }
    if (!data.name || data.name.trim().length < 2) { setError("name", "Give the application a name."); ok = false; }
    return ok;
  }

  // Offer a name derived from the description as a placeholder; it never overwrites typed input.
  const nameInput = form.elements.name;
  document.getElementById("description").addEventListener("input", (e) => {
    const m = e.target.value.match(/(?:build|create|make)\s+(?:an?\s+)?(.{3,40}?)(?:\s+(?:app|application|platform|website|with|that|for)\b|[.,]|$)/i);
    nameInput.placeholder = m ? m[1].replace(/\b\w/g, (c) => c.toUpperCase()).trim() : "e.g. FoodDash";
  });
  nameInput.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !nameInput.value && nameInput.placeholder && !nameInput.placeholder.startsWith("e.g.")) {
      nameInput.value = nameInput.placeholder; // Tab accepts the suggestion
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    if (!validate(data)) return;
    const startOptions = {
      wait_for_clarifications: !!data.wait_for_clarifications,
      approve_architecture: !!data.approve_architecture,
    };
    delete data.wait_for_clarifications; delete data.approve_architecture;
    for (const k of ["requirements", "additional_instructions"]) if (!data[k].trim()) delete data[k];
    submit.disabled = true;
    status.textContent = "Creating project workspace…";
    try {
      const project = await api("/api/projects", { method: "POST", body: data });
      status.textContent = "Starting the agents…";
      await api(`/api/projects/${project.id}/start`, { method: "POST", body: startOptions });
      toast(`Project “${project.name}” created — agents are working on it.`, "success", 6000);
      location.href = `workspace.html?project=${encodeURIComponent(project.id)}`;
    } catch (err) {
      if (err instanceof ApiError && err.body.details && err.body.details.errors) {
        err.body.details.errors.forEach((x) => setError(x.field, x.message));
      }
      status.textContent = "";
      toast(err.message, "error");
      submit.disabled = false;
    }
  });

  loadProviders().catch((err) => toast(`Could not load providers: ${err.message}`, "error"));
})();
