/* Live event stream from the backend EventManager with auto-reconnect. */
(function () {
  "use strict";

  class LiveSocket {
    constructor(channel = "") {
      this.url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws${channel ? "/" + encodeURIComponent(channel) : ""}`;
      this.handlers = new Set();
      this.retry = 0;
      this.connect();
    }

    connect() {
      this.ws = new WebSocket(this.url);
      this.ws.onopen = () => { this.retry = 0; this.setStatus(true); };
      this.ws.onmessage = (e) => {
        let evt;
        try { evt = JSON.parse(e.data); } catch (_) { return; }
        if (evt.event_type === "ws.heartbeat") return;
        this.handlers.forEach((h) => h(evt));
      };
      this.ws.onclose = () => {
        this.setStatus(false);
        const delay = Math.min(1000 * 2 ** this.retry++, 15000);
        setTimeout(() => this.connect(), delay);
      };
      this.ws.onerror = () => this.ws.close();
    }

    setStatus(online) {
      const dot = document.getElementById("ws-dot");
      const label = document.getElementById("ws-label");
      if (dot) dot.className = `dot ${online ? "success pulse" : "danger"}`;
      if (label) label.textContent = online ? "Live updates connected" : "Reconnecting…";
    }

    on(handler) { this.handlers.add(handler); return () => this.handlers.delete(handler); }
  }

  window.DF = window.DF || {};
  window.DF.LiveSocket = LiveSocket;
})();
