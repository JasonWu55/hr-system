module.exports = {
  content: ["./templates/**/*.html", "./static/**/*.js"],
  theme: { extend: {
    colors: {
      bg: "#F8FAFC", surface: "#FFFFFF", "surface-2": "#F1F5F9", primary: "#4F46E5",
      ink: "#0F172A", body: "#334155", muted: "#64748B", line: "#E2E8F0", destructive: "#DC2626",
      status: {
        "pending-fg": "#92400E", "pending-bg": "#FEF3C7",
        "approved-fg": "#065F46", "approved-bg": "#D1FAE5",
        "rejected-fg": "#991B1B", "rejected-bg": "#FEE2E2",
        "revoked-fg": "#475569", "revoked-bg": "#E2E8F0",
      },
    },
    fontFamily: {
      sans: ["Inter", "ui-sans-serif", "system-ui", "sans-serif"],
      mono: ["JetBrains Mono", "ui-monospace", "monospace"],
    },
  }},
}
