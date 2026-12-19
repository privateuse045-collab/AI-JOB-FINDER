const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

const STATE_CHANGING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function getCsrfTokenFromCookie() {
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith("csrf_token="));
  return match ? decodeURIComponent(match.split("=")[1]) : "";
}

let csrfInitPromise = null;

export async function ensureCsrfToken() {
  const existing = getCsrfTokenFromCookie();
  if (existing) {
    return existing;
  }

  if (!csrfInitPromise) {
    csrfInitPromise = (async () => {
      const res = await fetch(`${API_BASE}/api/auth/csrf`, {
        method: "GET",
        credentials: "include",
      });
      if (!res.ok) {
        throw new Error("Failed to initialize CSRF token");
      }
      const data = await res.json();
      return data.csrf_token || getCsrfTokenFromCookie();
    })().finally(() => {
      csrfInitPromise = null;
    });
  }

  return csrfInitPromise;
}

export async function apiFetch(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = {
    ...(options.headers || {}),
  };

  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  if (STATE_CHANGING_METHODS.has(method)) {
    const csrfToken = await ensureCsrfToken();
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    method,
    headers,
    credentials: "include",
  });

  return response;
}
