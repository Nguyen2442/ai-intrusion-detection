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
  listVideos: () => request("/api/v1/videos"),
  startVideo: (streamName) => request(`/api/v1/videos/${encodeURIComponent(streamName)}/start`, { method: "POST" }),
  stopVideo: (streamName) => request(`/api/v1/videos/${encodeURIComponent(streamName)}/stop`, { method: "POST" }),
  deleteVideo: (streamName) => request(`/api/v1/videos/${encodeURIComponent(streamName)}`, { method: "DELETE" }),
  uploadVideo: (file, opts = {}, onProgress = null) =>
    new Promise((resolve, reject) => {
      const form = new FormData();
      form.append("file", file);
      form.append("auto_stream", String(opts.auto_stream ?? true));
      form.append("auto_register_camera", String(opts.auto_register_camera ?? true));
      if (opts.camera_name) form.append("camera_name", opts.camera_name);
      if (opts.target_fps != null) form.append("target_fps", String(opts.target_fps));
      if (opts.confidence_threshold != null) {
        form.append("confidence_threshold", String(opts.confidence_threshold));
      }

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/v1/videos/upload", true);
      xhr.upload.addEventListener("progress", (e) => {
        if (onProgress && e.lengthComputable && e.total > 0) {
          onProgress({
            loaded: e.loaded,
            total: e.total,
            percent: Math.min(99, Math.round((e.loaded / e.total) * 100)),
            processing: false,
          });
        }
      });
      xhr.upload.addEventListener("load", () => {
        if (onProgress) {
          onProgress({
            loaded: file.size || 0,
            total: file.size || 0,
            percent: 100,
            processing: true,
          });
        }
      });
      xhr.addEventListener("load", () => {
        let data = null;
        if (xhr.responseText) {
          try {
            data = JSON.parse(xhr.responseText);
          } catch {
            data = xhr.responseText;
          }
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
        } else {
          const msg = (data && data.detail) || `HTTP ${xhr.status}`;
          reject(new Error(typeof msg === "string" ? msg : JSON.stringify(msg)));
        }
      });
      xhr.addEventListener("error", () => {
        reject(new Error("Network error during video upload"));
      });
      xhr.send(form);
    }),
};
