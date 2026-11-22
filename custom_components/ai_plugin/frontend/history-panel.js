/* Admin-only, in-memory Assist history. Never persist transcript in the browser. */
class AiPluginHistoryPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.entries = [];
    this.groups = [];
    this.entry = "";
    this.group = null;
    this.request = 0;
    this.identity = 0;
    this.error = "";
  }
  set hass(value) {
    const userId = value?.user?.id;
    const isAdmin = value?.user?.is_admin === true;
    const changed = !this._hass || this._userId !== userId || this._isAdmin !== isAdmin;
    this._hass = value;
    this._userId = userId;
    this._isAdmin = isAdmin;
    if (!changed) return;
    ++this.request;
    ++this.identity;
    this.entries = [];
    this.entry = "";
    this.groups = [];
    this.group = null;
    this.error = "";
    this.render();
    if (isAdmin) this.loadEntries();
  }
  set panel(value) { this._panel = value; }
  t(en, de) { return this._hass?.language?.startsWith("de") ? de : en; }
  connectedCallback() { this.render(); }
  disconnectedCallback() { ++this.request; this.group = null; this.groups = []; this.render(); }
  async call(type, fields = {}) {
    return this._hass.callWS({ type: `ai_plugin/history/${type}`, ...fields });
  }
  async loadEntries(recover = true) {
    const request = ++this.request;
    try {
      const result = await this.call("list", this.entry ? { entry_id: this.entry } : {});
      if (request !== this.request) return;
      this.entries = result.entries;
      if (!this.entry && this.entries.length) {
        this.entry = this.entries[0].entry_id;
        return this.loadEntries(recover);
      }
      this.groups = result.groups || [];
      this.error = "";
      if (this.group) {
        const id = this.group.group_id;
        if (!this.groups.some(group => group.group_id === id)) this.group = null;
        else return this.selectGroup(id);
      }
    } catch (err) {
      if (request !== this.request) return;
      // Never keep showing a transcript we can no longer vouch for.
      this.group = null;
      this.groups = [];
      if (recover && this.entry && err?.code === "not_found") {
        // The selected entry was unloaded: re-read which entries still exist.
        this.entry = "";
        this.render();
        return this.loadEntries(false);
      }
      this.error = "Unable to load history.";
    }
    if (request === this.request) this.render();
  }
  async selectGroup(id) {
    const request = ++this.request;
    try {
      const result = await this.call("get", { entry_id: this.entry, group_id: id });
      if (request !== this.request) return;
      this.group = result.group;
      this.error = "";
    } catch (err) {
      if (request !== this.request) return;
      this.group = null;
      if (err?.code === "not_found") { this.render(); return this.loadEntries(); }
      this.error = "Unable to load conversation.";
    }
    if (request === this.request) this.render();
  }
  async clearHistory() {
    if (!this.entry || !window.confirm("Clear recent Assist history for this integration? This cannot be undone.")) return;
    const entry = this.entry;
    const identity = this.identity;
    ++this.request;
    this.group = null;
    this.groups = [];
    this.render();
    try {
      await this.call("clear", { entry_id: entry });
      if (this.entry === entry && this.identity === identity && this.isConnected) {
        ++this.request;
        this.group = null;
        this.groups = [];
        this.render();
        await this.loadEntries();
      }
    } catch (_) {
      if (this.entry === entry && this.identity === identity && this.isConnected) { this.error = "Unable to clear history."; this.render(); }
    }
  }
  node(tag, text, parent) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    parent.appendChild(el);
    return el;
  }
  render() {
    const root = this.shadowRoot;
    root.replaceChildren();
    const style = this.node("style", undefined, root);
    style.textContent = `:host{display:block;color:var(--primary-text-color);font-family:var(--paper-font-body1_-_font-family, sans-serif)} main{padding:24px;max-width:1000px;margin:auto} button,select{padding:8px;margin:4px} article{background:var(--card-background-color);padding:16px;margin:12px 0;border-radius:8px} pre{white-space:pre-wrap;overflow-wrap:anywhere} .error{color:var(--error-color)}`;
    const main = this.node("main", undefined, root);
    this.node("h1", this.t("Assist history", "Assist-Verlauf"), main);
    if (this._hass?.user?.is_admin !== true) { this.node("p", this.t("Administrator access required.", "Administratorzugriff erforderlich."), main); return; }
    this.node("p", this.t("Recent in-memory conversations. Cleared on restart or integration unload.", "Letzte Gespräche im Arbeitsspeicher. Bei Neustart oder Entladen gelöscht."), main);
    if (this.error) this.node("p", this.error, main).className = "error";
    const select = this.node("select", undefined, main);
    select.setAttribute("aria-label", "Integration");
    for (const entry of this.entries) {
      const option = this.node("option", entry.title, select);
      option.value = entry.entry_id;
      option.selected = entry.entry_id === this.entry;
    }
    select.onchange = () => { ++this.request; this.entry = select.value; this.group = null; this.groups = []; this.render(); this.loadEntries(); };
    const refresh = this.node("button", this.t("Refresh", "Aktualisieren"), main);
    refresh.onclick = () => this.loadEntries();
    const clear = this.node("button", this.t("Clear history", "Verlauf löschen"), main);
    clear.disabled = !this.entry;
    clear.onclick = () => this.clearHistory();
    const list = this.node("section", undefined, main);
    this.node("h2", this.t("Conversations", "Gespräche"), list);
    if (!this.groups.length) this.node("p", this.t("No conversations.", "Keine Gespräche."), list);
    for (const group of this.groups) {
      const button = this.node("button", `${group.last_activity} · ${group.turn_count} turns · ${group.last_state}`, list);
      button.onclick = () => this.selectGroup(group.group_id);
    }
    if (!this.group) return;
    for (const turn of this.group.turns) {
      const card = this.node("article", undefined, main);
      this.node("h3", `${turn.started} · ${turn.state} · ${turn.elapsed_ms} ms`, card);
      this.node("strong", this.t("Prompt", "Eingabe"), card);
      this.node("pre", turn.prompt + (turn.prompt_truncated ? " … [truncated]" : ""), card);
      if (turn.partial) {
        this.node("strong", this.t("Released partial", "Ausgegebene Teile"), card);
        this.node("pre", turn.partial + (turn.partial_truncated ? " … [truncated]" : ""), card);
      }
      if (turn.final !== null) {
        this.node("strong", this.t("Final", "Antwort"), card);
        this.node("pre", turn.final + (turn.final_truncated ? " … [truncated]" : ""), card);
      }
      if (turn.error) this.node("p", `Error: ${turn.error}`, card);
      const details = this.node("details", undefined, card);
      this.node("summary", `Events (${turn.events.length}, ${turn.events_dropped} dropped)`, details);
      for (const event of turn.events) this.node("pre", JSON.stringify(event), details);
    }
  }
}
customElements.define("ai-plugin-history-panel", AiPluginHistoryPanel);
