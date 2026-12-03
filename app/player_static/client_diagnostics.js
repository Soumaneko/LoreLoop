import { desktopHeaders } from "./api.js";

export function installClientDiagnostics() {
  window.addEventListener("error", event => {
    const message = String(event.message || event.error || "").slice(0, 2000);
    if (!message.trim()) return;
    fetch("/api/player/diagnostics", {
      method: "POST",
      headers: desktopHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        message,
        context: "window_error",
        stack: String(event.error?.stack || "").slice(0, 8000),
        path: window.location.pathname,
      }),
      keepalive: true,
    }).catch(() => {});
  });
}
