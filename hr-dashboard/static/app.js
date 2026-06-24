// Dashboard front-end helpers — shared Alpine components + small utilities that the
// per-page templates build on. Zero-build: plain ES, no modules/bundler.
//
// Loaded *before* Alpine core (defer order in base.html), so everything that must
// exist when Alpine boots is registered on the `alpine:init` event.

// ---- tiny utilities (global, usable from any inline Alpine expression) ----
window.hr = {
  // Same-origin fetch against the /api/* proxy. A logged-out session returns 401 →
  // bounce to /login. Throws on non-OK so callers can show an error state.
  async api(method, path, body) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    if (res.status === 401) {
      window.location.href = "/login";
      throw new Error("unauthenticated");
    }
    let data = null;
    const ctype = res.headers.get("content-type") || "";
    if (ctype.includes("application/json")) {
      data = await res.json().catch(() => null);
    }
    if (!res.ok) {
      const detail = (data && (data.detail || data.message)) || `Request failed (${res.status})`;
      const err = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
      err.status = res.status;
      throw err;
    }
    return data;
  },

  // Status → badge classes. Covers leave statuses + api-key active/revoked.
  badge(status) {
    const map = {
      pending:  "bg-status-pending-bg text-status-pending-fg",
      approved: "bg-status-approved-bg text-status-approved-fg",
      active:   "bg-status-approved-bg text-status-approved-fg",
      rejected: "bg-status-rejected-bg text-status-rejected-fg",
      revoked:  "bg-status-revoked-bg text-status-revoked-fg",
    };
    return map[status] || "bg-surface-2 text-muted";
  },

  // Format an ISO date/datetime → short, locale-stable display. Returns "—" for null.
  fmtDate(v) {
    if (!v) return "—";
    const d = new Date(v);
    if (isNaN(d)) return v;
    return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "2-digit" });
  },
  fmtDateTime(v) {
    if (!v) return "—";
    const d = new Date(v);
    if (isNaN(d)) return v;
    return d.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  },
  fmtTime(v) {
    if (!v) return "—";
    const d = new Date(v);
    if (isNaN(d)) return v;
    return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  },

  // Copy text to clipboard with a readonly-field fallback for non-secure contexts.
  async copy(text, fallbackEl) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) { /* fall through to legacy path */ }
    try {
      const el = fallbackEl || document.createElement("textarea");
      if (!fallbackEl) {
        el.value = text;
        el.style.position = "fixed";
        el.style.opacity = "0";
        document.body.appendChild(el);
      }
      el.focus();
      el.select();
      const ok = document.execCommand("copy");
      if (!fallbackEl) document.body.removeChild(el);
      return ok;
    } catch (e) {
      return false;
    }
  },

  _iconsQueued: false,

  // Re-run Lucide after Alpine injects/swaps DOM. Calls are coalesced so a table
  // render with many icons schedules one pass instead of one pass per icon.
  icons() {
    if (this._iconsQueued) return;
    this._iconsQueued = true;
    requestAnimationFrame(() => {
      this._iconsQueued = false;
      if (!window.lucide) return;

      // lucide.createIcons() copies attributes from the placeholder to the SVG.
      // Leaving x-init on icon placeholders creates an Alpine mutation loop:
      // <i x-init> -> <svg x-init> -> Alpine initializes it -> render icons again.
      document.querySelectorAll("[data-lucide][x-init]").forEach((el) => {
        el.removeAttribute("x-init");
      });

      // Avoid replacing already-rendered SVGs on every pass. If Alpine changes a
      // bound data-lucide value, the marker will differ and the icon is re-rendered.
      const stable = [];
      document.querySelectorAll("svg[data-lucide][data-lucide-rendered]").forEach((svg) => {
        const name = svg.getAttribute("data-lucide");
        if (name && svg.getAttribute("data-lucide-rendered") === name) {
          stable.push([svg, name]);
          svg.removeAttribute("data-lucide");
        }
      });

      window.lucide.createIcons();

      stable.forEach(([svg, name]) => {
        if (svg.isConnected && !svg.hasAttribute("data-lucide")) {
          svg.setAttribute("data-lucide", name);
        }
      });
      document.querySelectorAll("svg[data-lucide]").forEach((svg) => {
        const name = svg.getAttribute("data-lucide");
        if (name) svg.setAttribute("data-lucide-rendered", name);
      });
    });
  },
};

document.addEventListener("alpine:init", () => {
  // ---- toast store: hr.toast(message, type) auto-dismisses ~3.5s ----
  Alpine.store("toasts", {
    items: [],
    _id: 0,
    push(message, type = "success") {
      const id = ++this._id;
      this.items.push({ id, message, type });
      setTimeout(() => this.dismiss(id), 3500);
    },
    dismiss(id) {
      this.items = this.items.filter((t) => t.id !== id);
    },
  });
  // Convenience global so any handler can fire a toast.
  window.hr.toast = (message, type) => Alpine.store("toasts").push(message, type);

  // ---- reusable confirm dialog store (shared, for destructive actions) ----
  Alpine.store("confirm", {
    open: false,
    title: "",
    body: "",
    confirmLabel: "Confirm",
    destructive: true,
    _resolve: null,
    ask({ title, body, confirmLabel = "Confirm", destructive = true }) {
      this.title = title;
      this.body = body;
      this.confirmLabel = confirmLabel;
      this.destructive = destructive;
      this.open = true;
      window.hr.icons();
      return new Promise((resolve) => { this._resolve = resolve; });
    },
    settle(value) {
      this.open = false;
      if (this._resolve) { this._resolve(value); this._resolve = null; }
    },
  });
  window.hr.confirm = (opts) => Alpine.store("confirm").ask(opts);
});
