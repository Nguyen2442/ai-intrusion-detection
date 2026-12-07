/** Thin typed API client wrapping REST endpoints. */

async function request(url, options = {}) {
  const resp = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  if (resp.status === 204) return null;
  const text = await resp.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!resp.ok) {
    const msg = (data && data.detail) || `HTTP ${resp.status}`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

export const api = {
  listCameras: () => request("/api/v1/cameras"),
  createCamera: (payload) => request("/api/v1/cameras", { method: "POST", body: JSON.stringify(payload) }),
  updateCamera: (id, patch) => request(`/api/v1/cameras/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  replaceRois: (id, rois) => request(`/api/v1/cameras/${encodeURIComponent(id)}/rois`, { method: "PUT", body: JSON.stringify({ rois }) }),
  deleteCamera: (id) => request(`/api/v1/cameras/${encodeURIComponent(id)}`, { method: "DELETE" }),
  probeCamera: (id) => request(`/api/v1/cameras/${encodeURIComponent(id)}/probe`, { method: "POST" }),
  probeUrl: (rtsp_url) => request("/api/v1/cameras/probe-url", { method: "POST", body: JSON.stringify({ rtsp_url }) }),
  loadDemoPreset: () => request("/api/v1/cameras/presets/demo", { method: "POST" }),
  exportConfig: () => request("/api/v1/config/export"),
  importConfig: (rawText) => {
    const trimmed = rawText.trim();
    if (trimmed.startsWith("{")) {
      return request("/api/v1/config/import", { method: "POST", body: trimmed });
    }
    return request("/api/v1/config/import", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: rawText,
    });
  },
  listEvents: (params = {}) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== "" && v != null) q.set(k, String(v));
    }
    return request(`/api/v1/events?${q.toString()}`);
  },
  clearEvents: () => request("/api/v1/events", { method: "DELETE" }),
  getMetrics: () => request("/api/v1/metrics"),
  simulatorStatus: () => request("/api/v1/simulator/status"),
  simulatorStart: () => request("/api/v1/simulator/start", { method: "POST" }),
  simulatorStop: () => request("/api/v1/simulator/stop", { method: "POST" }),
};
