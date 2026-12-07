import { api } from "/static/api.js";
import { RoiCanvasEditor } from "/static/roi-editor.js";

const state = {
  activeTab: "live",
  cameras: [],
  focusedCameraId: null,
  liveFeedTimers: new Map(),
  liveFeedAborts: new Map(),
  liveObjectUrls: new Map(),
  feedVersion: 0,
  alertFeed: [],
  roiDraftZones: [],
  selectedRoiId: null,
  eventsOffset: 0,
  eventsLimit: 50,
  eventsTotal: 0,
  editingCameraId: null,
  ws: null,
  uploadJobs: [],
  uploadJobSeq: 0,
  uploadWorkersActive: 0,
  uploadTrayOpen: false,
};

const $ = (id) => document.getElementById(id);

function showToast(message, variant = "info") {
  const stack = $("toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${variant}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

function formatTime(iso) {
  try {
    return new Date(iso).toLocaleTimeString([], { hour12: false });
  } catch {
    return iso;
  }
}

function escapeHtml(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* ---------------- Tab Routing ---------------- */

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${tabName}`);
  });

  if (tabName === "live") {
    mountCameraFeeds();
  } else {
    unmountCameraFeeds();
  }

  if (tabName === "roi") {
    syncRoiCameraSelect();
    loadSelectedCameraIntoRoiEditor();
  } else if (tabName === "events") {
    refreshEvents();
  } else if (tabName === "cameras") {
    refreshSimulator();
    refreshMetrics();
    renderCamerasTable();
  }
}

/* ---------------- Live Monitor ---------------- */

function unmountCameraFeeds() {
  state.feedVersion += 1;
  for (const timer of state.liveFeedTimers.values()) {
    clearTimeout(timer);
  }
  state.liveFeedTimers.clear();
  for (const ctrl of state.liveFeedAborts.values()) {
    ctrl.abort();
  }
  state.liveFeedAborts.clear();
  for (const url of state.liveObjectUrls.values()) {
    URL.revokeObjectURL(url);
  }
  state.liveObjectUrls.clear();
  document.querySelectorAll(".cam-feed-img").forEach((img) => {
    img.src = "";
  });
}

function mountCameraFeeds() {
  unmountCameraFeeds();
  if (state.activeTab !== "live") return;

  const visible = state.focusedCameraId
    ? state.cameras.filter((c) => c.id === state.focusedCameraId)
    : state.cameras;

  const useMjpeg = Boolean(state.focusedCameraId) || visible.length <= 3;
  const version = state.feedVersion;

  visible.forEach((cam) => {
    const img = document.getElementById(`feed-${cam.id}`);
    const placeholder = document.getElementById(`placeholder-${cam.id}`);
    if (!img) return;
    if (!cam.enabled) {
      if (placeholder) {
        placeholder.classList.remove("hidden");
        placeholder.textContent = "Camera disabled";
      }
      return;
    }

    if (useMjpeg) {
      img.onload = () => placeholder?.classList.add("hidden");
      img.onerror = () => placeholder?.classList.remove("hidden");
      img.src = `/api/v1/streams/${encodeURIComponent(cam.id)}/mjpeg?v=${version}`;
    } else {
      // Adaptive fetch->Blob->ObjectURL loop avoids Chrome's 6-connection cap and avoids double-fetch under no-store
      const pullNext = async () => {
        if (state.activeTab !== "live" || state.feedVersion !== version) return;
        const ctrl = new AbortController();
        state.liveFeedAborts.set(cam.id, ctrl);
        try {
          const resp = await fetch(`/api/v1/streams/${encodeURIComponent(cam.id)}/snapshot?t=${Date.now()}`, {
            signal: ctrl.signal,
            cache: "no-store",
          });
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          const blob = await resp.blob();
          if (state.activeTab !== "live" || state.feedVersion !== version) return;
          const nextUrl = URL.createObjectURL(blob);
          const prevUrl = state.liveObjectUrls.get(cam.id);
          img.onload = () => {
            if (prevUrl) URL.revokeObjectURL(prevUrl);
            placeholder?.classList.add("hidden");
          };
          state.liveObjectUrls.set(cam.id, nextUrl);
          img.src = nextUrl;
          const t = setTimeout(pullNext, 100);
          state.liveFeedTimers.set(cam.id, t);
        } catch (err) {
          if (err.name === "AbortError" || state.activeTab !== "live" || state.feedVersion !== version) return;
          placeholder?.classList.remove("hidden");
          const t = setTimeout(pullNext, 700);
          state.liveFeedTimers.set(cam.id, t);
        }
      };
      pullNext();
    }
  });
}

function renderCameraGrid() {
  const grid = $("camera-grid");
  const empty = $("live-empty");
  if (state.focusedCameraId && !state.cameras.some((c) => c.id === state.focusedCameraId)) {
    state.focusedCameraId = null;
  }
  const visible = state.focusedCameraId
    ? state.cameras.filter((c) => c.id === state.focusedCameraId)
    : state.cameras;

  $("live-cam-count").textContent = `${state.cameras.length} camera${state.cameras.length === 1 ? "" : "s"}`;
  $("btn-exit-focus").classList.toggle("hidden", !state.focusedCameraId);

  const cols = state.focusedCameraId ? "1" : $("grid-cols").value;
  grid.className = "camera-grid" + (cols !== "auto" ? ` cols-${cols}` : "");

  if (visible.length === 0) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  grid.innerHTML = visible
    .map((cam, idx) => {
      const rt = cam.runtime || {};
      const statusLower = (rt.status || "STOPPED").toLowerCase();
      const alarming = (rt.active_intrusions || 0) > 0;
      const chLabel = `CH-${String(idx + 1).padStart(2, "0")}`;
      return `
        <article class="cam-card ${alarming ? "alarming" : ""}" id="card-${escapeHtml(cam.id)}">
          <div class="cam-card-head">
            <div class="cam-ident">
              <span class="cam-ch mono">${chLabel}</span>
              <span class="cam-title">${escapeHtml(cam.name)}</span>
              <span class="cam-id-tag mono">${escapeHtml(cam.id)}</span>
            </div>
            <div class="section-controls">
              <span class="badge ${alarming ? "dwell" : "hidden"}" id="alarm-${escapeHtml(cam.id)}">
                ALERT ${rt.active_intrusions || 0}
              </span>
              <span class="badge ${statusLower}" id="status-${escapeHtml(cam.id)}">${escapeHtml(rt.status || "STOPPED")}</span>
            </div>
          </div>
          <div class="cam-media" data-focus-cam="${escapeHtml(cam.id)}" title="Click to focus / unfocus">
            <img class="cam-feed-img" id="feed-${escapeHtml(cam.id)}" alt="${escapeHtml(cam.name)}" />
            <div class="cam-placeholder" id="placeholder-${escapeHtml(cam.id)}">Connecting to RTSP stream...</div>
          </div>
          <div class="cam-card-foot">
            <span class="muted small mono" id="stats-${escapeHtml(cam.id)}">
              ${Number(rt.inference_fps || 0).toFixed(1)} FPS · ${Number(rt.latency_ms || 0).toFixed(0)} ms · ${cam.rois.length} RoI
            </span>
            <div class="section-controls">
              <button class="btn btn-xs btn-secondary" data-edit-roi="${escapeHtml(cam.id)}">RoIs</button>
              <button class="btn btn-xs btn-secondary" id="evt-btn-${escapeHtml(cam.id)}" data-view-events="${escapeHtml(cam.id)}">Events (${cam.total_events || 0})</button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");

  grid.querySelectorAll("[data-focus-cam]").forEach((el) => {
    el.addEventListener("click", () => {
      const cid = el.dataset.focusCam;
      state.focusedCameraId = state.focusedCameraId === cid ? null : cid;
      renderCameraGrid();
    });
  });

  grid.querySelectorAll("[data-edit-roi]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      $("roi-camera-select").value = btn.dataset.editRoi;
      switchTab("roi");
    });
  });

  grid.querySelectorAll("[data-view-events]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      $("flt-camera").value = btn.dataset.viewEvents;
      switchTab("events");
    });
  });

  if (state.activeTab === "live") {
    mountCameraFeeds();
  }
}

function updateTelemetryDom(metrics) {
  $("kpi-fps").textContent = Number(metrics.total_inference_fps || 0).toFixed(1);
  $("kpi-events").textContent = String(metrics.total_events || 0);
  $("kpi-sys").textContent = `${Number(metrics.cpu_percent || 0).toFixed(0)}% / ${Number(metrics.memory_rss_mb || 0).toFixed(0)}M`;

  const totalIntrusions = (metrics.cameras || []).reduce((acc, c) => acc + (c.active_intrusions || 0), 0);
  $("kpi-intrusions").textContent = String(totalIntrusions);

  (metrics.cameras || []).forEach((rt) => {
    const cam = state.cameras.find((c) => c.id === rt.camera_id);
    if (cam) cam.runtime = rt;
    const card = document.getElementById(`card-${rt.camera_id}`);
    const statusEl = document.getElementById(`status-${rt.camera_id}`);
    const alarmEl = document.getElementById(`alarm-${rt.camera_id}`);
    const statsEl = document.getElementById(`stats-${rt.camera_id}`);
    if (card) card.classList.toggle("alarming", rt.active_intrusions > 0);
    if (statusEl) {
      statusEl.textContent = rt.status;
      statusEl.className = `badge ${rt.status.toLowerCase()}`;
    }
    if (alarmEl) {
      alarmEl.textContent = `ALERT ${rt.active_intrusions}`;
      alarmEl.classList.toggle("hidden", rt.active_intrusions <= 0);
    }
    if (statsEl && cam) {
      statsEl.textContent = `${Number(rt.inference_fps || 0).toFixed(1)} FPS · ${Number(rt.latency_ms || 0).toFixed(0)} ms · ${cam.rois.length} RoI`;
    }
  });
}

function pushAlertToFeed(ev) {
  state.alertFeed.unshift(ev);
  if (state.alertFeed.length > 40) state.alertFeed.pop();
  renderAlertFeed();

  const cam = state.cameras.find((c) => c.id === ev.camera_id);
  if (cam) {
    cam.total_events = (cam.total_events || 0) + 1;
    const evtBtn = document.getElementById(`evt-btn-${cam.id}`);
    if (evtBtn) evtBtn.textContent = `Events (${cam.total_events})`;
  }

  if (ev.event_type === "ENTER" || ev.event_type === "DWELL") {
    $("alert-banner-text").textContent =
      `[${ev.event_type}] ${ev.object_class} (#${ev.track_id}) in "${ev.roi_name}" on ${ev.camera_name} (${(ev.confidence * 100).toFixed(0)}%)`;
    $("alert-banner").classList.remove("hidden");
  }
}

function renderAlertFeed() {
  const container = $("alert-feed");
  if (state.alertFeed.length === 0) {
    container.innerHTML = `<div class="muted empty-feed">Waiting for intrusion events...</div>`;
    return;
  }
  container.innerHTML = state.alertFeed
    .map((ev, idx) => {
      const cls = ev.event_type.toLowerCase();
      return `
        <div class="feed-item ev-${cls}" data-feed-idx="${idx}">
          <div class="feed-item-top">
            <span class="badge ${cls}">${escapeHtml(ev.event_type)}</span>
            <span class="muted small mono">${formatTime(ev.occurred_at)}</span>
          </div>
          <div><strong>${escapeHtml(ev.object_class)}</strong> #${ev.track_id} · ${escapeHtml(ev.roi_name)}</div>
          <div class="muted small">${escapeHtml(ev.camera_name)} · conf ${(ev.confidence * 100).toFixed(0)}%</div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-feed-idx]").forEach((el) => {
    el.addEventListener("click", () => {
      const ev = state.alertFeed[Number(el.dataset.feedIdx)];
      if (ev) openCaptureModal(ev);
    });
  });
}

/* ---------------- RoI Canvas Editor ---------------- */

let roiEditor = null;

function syncRoiCameraSelect() {
  const sel = $("roi-camera-select");
  const prev = sel.value;
  sel.innerHTML = state.cameras
    .map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)} (${escapeHtml(c.id)})</option>`)
    .join("");
  if (prev && state.cameras.some((c) => c.id === prev)) {
    sel.value = prev;
  }
}

async function loadSelectedCameraIntoRoiEditor() {
  const camId = $("roi-camera-select").value;
  const cam = state.cameras.find((c) => c.id === camId);
  if (!cam) {
    state.roiDraftZones = [];
    renderRoiList();
    roiEditor.setRois([]);
    return;
  }
  state.roiDraftZones = JSON.parse(JSON.stringify(cam.rois || []));
  state.selectedRoiId = state.roiDraftZones[0]?.id || null;
  const rt = cam.runtime || {};
  roiEditor.setNativeSize(rt.frame_width || 960, rt.frame_height || 540);
  renderRoiList();
  roiEditor.setRois(state.roiDraftZones, state.selectedRoiId);
  if (state.roiDraftZones[0]) populateRoiForm(state.roiDraftZones[0]);

  await roiEditor.loadSnapshot(`/api/v1/streams/${encodeURIComponent(camId)}/snapshot?raw=true&t=${Date.now()}`);
}

function populateRoiForm(roi) {
  $("roi-id").value = roi.id || "";
  $("roi-name").value = roi.name || "";
  const coordMode = roi.coord_mode || "normalized";
  $("roi-coord-mode").value = coordMode;
  roiEditor.setCoordMode(coordMode);
  $("roi-anchor").value = roi.anchor_strategy || "hybrid";
  $("roi-dwell").value = roi.dwell_seconds ?? 3.0;
  $("roi-overlap").value = roi.min_overlap_ratio ?? 0.25;
  $("roi-debounce").value = roi.enter_debounce_frames ?? 3;
  $("roi-exit-grace").value = roi.exit_grace_seconds ?? 1.5;
  $("roi-points-json").value = JSON.stringify(roi.points || [], null, 2);
  const allowed = new Set(roi.allowed_classes || []);
  $("roi-classes").querySelectorAll("input[type=checkbox]").forEach((cb) => {
    cb.checked = allowed.has(cb.value);
  });
  roiEditor.setDraftPoints(roi.points || []);
}

function startNewRoiDraft() {
  const nextIdx = state.roiDraftZones.length + 1;
  let candidate = `zone_${nextIdx}`;
  const existing = new Set(state.roiDraftZones.map((r) => r.id));
  while (existing.has(candidate)) candidate = `zone_${existing.size + Math.floor(Math.random() * 90 + 10)}`;
  state.selectedRoiId = null;
  $("roi-id").value = candidate;
  $("roi-name").value = `Zone ${nextIdx}`;
  $("roi-points-json").value = "[]";
  roiEditor.clearDraft();
  roiEditor.setRois(state.roiDraftZones, null);
  renderRoiList();
}

function renderRoiList() {
  const list = $("roi-list");
  if (state.roiDraftZones.length === 0) {
    list.innerHTML = `<div class="muted small">No zones configured on this camera yet. Draw on canvas and click "Apply Zone to List".</div>`;
    return;
  }
  list.innerHTML = state.roiDraftZones
    .map(
      (r) => `
      <div class="roi-item ${r.id === state.selectedRoiId ? "active" : ""}" data-roi-id="${escapeHtml(r.id)}">
        <div>
          <strong>${escapeHtml(r.name)}</strong>
          <div class="muted small mono">${escapeHtml(r.id)} · ${escapeHtml(r.shape)} · ${escapeHtml(r.anchor_strategy)}</div>
        </div>
        <button class="btn btn-xs btn-danger" data-del-roi="${escapeHtml(r.id)}">Remove</button>
      </div>
    `
    )
    .join("");

  list.querySelectorAll("[data-roi-id]").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.dataset.delRoi) return;
      const rid = row.dataset.roiId;
      state.selectedRoiId = rid;
      const found = state.roiDraftZones.find((r) => r.id === rid);
      if (found) populateRoiForm(found);
      roiEditor.setRois(state.roiDraftZones, rid);
      renderRoiList();
    });
  });

  list.querySelectorAll("[data-del-roi]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const rid = btn.dataset.delRoi;
      state.roiDraftZones = state.roiDraftZones.filter((r) => r.id !== rid);
      if (state.selectedRoiId === rid) state.selectedRoiId = state.roiDraftZones[0]?.id || null;
      roiEditor.setRois(state.roiDraftZones, state.selectedRoiId);
      renderRoiList();
    });
  });
}

/* ---------------- Event History ---------------- */

async function refreshEvents(resetOffset = false) {
  if (resetOffset) state.eventsOffset = 0;
  try {
    const res = await api.listEvents({
      camera_id: $("flt-camera").value,
      event_type: $("flt-type").value,
      object_category: $("flt-category").value,
      object_class: $("flt-class").value,
      roi_id: $("flt-roi").value.trim(),
      limit: state.eventsLimit,
      offset: state.eventsOffset,
    });
    state.eventsTotal = res.total;
    $("events-total").textContent = `${res.total} events`;
    const pageNum = Math.floor(state.eventsOffset / state.eventsLimit) + 1;
    const totalPages = Math.max(1, Math.ceil(res.total / state.eventsLimit));
    $("events-page-info").textContent = `${pageNum}/${totalPages}`;
    $("btn-events-prev").disabled = state.eventsOffset <= 0;
    $("btn-events-next").disabled = state.eventsOffset + res.items.length >= res.total;
    const tbody = $("events-tbody");
    if (res.items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="10" class="muted">No intrusion events match the current filter.</td></tr>`;
      return;
    }
    tbody.innerHTML = res.items
      .map((ev, idx) => {
        const cls = ev.event_type.toLowerCase();
        return `
          <tr data-ev-idx="${idx}">
            <td class="mono">${formatTime(ev.occurred_at)}</td>
            <td>${escapeHtml(ev.camera_name)}</td>
            <td><span class="badge ${cls}">${escapeHtml(ev.event_type)}</span></td>
            <td>${escapeHtml(ev.object_class)} <span class="muted small">(${escapeHtml(ev.object_category)})</span></td>
            <td>${escapeHtml(ev.roi_name)}</td>
            <td class="mono">#${ev.track_id}</td>
            <td class="mono">${(ev.confidence * 100).toFixed(0)}%</td>
            <td class="mono">${ev.frame_number}</td>
            <td class="mono">${Number(ev.dwell_seconds || 0).toFixed(1)}s</td>
            <td>${ev.capture_url ? `<button class="btn btn-xs btn-secondary" data-view-cap="${idx}">View</button>` : `<span class="muted">—</span>`}</td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-view-cap]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ev = res.items[Number(btn.dataset.viewCap)];
        if (ev) openCaptureModal(ev);
      });
    });
  } catch (err) {
    showToast(`Failed loading events: ${err.message}`, "error");
  }
}

function openCaptureModal(ev) {
  $("capture-title").textContent = `${ev.event_type} · ${ev.object_class} (#${ev.track_id}) on ${ev.camera_name}`;
  const img = $("capture-img");
  if (ev.capture_url) {
    img.src = ev.capture_url;
    img.classList.remove("hidden");
  } else {
    img.classList.add("hidden");
  }
  $("capture-meta").textContent =
    `Time: ${ev.occurred_at} | Camera: ${ev.camera_id} | RoI: ${ev.roi_id} (${ev.roi_name}) | ` +
    `Conf: ${(ev.confidence * 100).toFixed(1)}% | Frame: ${ev.frame_number} | Dwell: ${ev.dwell_seconds}s`;
  $("modal-capture").classList.remove("hidden");
}

/* ---------------- Cameras, Simulator & Metrics ---------------- */

async function refreshSimulator() {
  try {
    const data = await api.listVideos();
    const box = $("sim-status-body");
    if (!data.items || data.items.length === 0) {
      box.innerHTML = `<p class="muted">No local or uploaded videos found. Click <strong>+ Upload Video</strong> above to add any .mp4/.mov/.avi/.mkv file.</p>`;
      return;
    }
    box.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>File</th><th>Source</th><th>Size</th><th>RTSP URL</th><th>State</th><th>Actions</th></tr></thead>
          <tbody>
            ${data.items
              .map(
                (v) => `
                <tr>
                  <td class="mono">${escapeHtml(v.filename)}</td>
                  <td><span class="badge">${v.source === "uploaded" ? "uploaded" : "local"}</span></td>
                  <td class="mono">${Number(v.size_mb).toFixed(1)} MB</td>
                  <td class="mono">${escapeHtml(v.rtsp_url)}</td>
                  <td><span class="badge ${v.running ? "online" : "offline"}">${v.running ? "STREAMING" : "IDLE"}</span></td>
                  <td class="section-controls">
                    <button class="btn btn-xs btn-secondary" data-vid-toggle="${escapeHtml(v.stream_name)}" data-vid-running="${v.running}">${v.running ? "Stop" : "Start"}</button>
                    <button class="btn btn-xs btn-secondary" data-vid-add-cam="${escapeHtml(v.stream_name)}" data-vid-url="${escapeHtml(v.rtsp_url)}">+ Camera</button>
                    ${v.deletable ? `<button class="btn btn-xs btn-danger" data-vid-del="${escapeHtml(v.stream_name)}">Delete</button>` : ""}
                  </td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;

    box.querySelectorAll("[data-vid-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const name = btn.dataset.vidToggle;
        const isRunning = btn.dataset.vidRunning === "true";
        try {
          if (isRunning) await api.stopVideo(name);
          else await api.startVideo(name);
          await refreshSimulator();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    box.querySelectorAll("[data-vid-add-cam]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await openCameraModal(null);
        $("cam-id").value = `cam_${btn.dataset.vidAddCam}`.slice(0, 64);
        $("cam-name").value = btn.dataset.vidAddCam.replaceAll("_", " ");
        $("cam-url").value = btn.dataset.vidUrl;
      });
    });

    box.querySelectorAll("[data-vid-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api.deleteVideo(btn.dataset.vidDel);
          showToast(`Deleted uploaded video ${btn.dataset.vidDel}`, "success");
          await refreshSimulator();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  } catch (err) {
    $("sim-status-body").textContent = err.message;
  }
}

async function refreshMetrics() {
  try {
    const m = await api.getMetrics();
    $("metrics-summary").innerHTML = `
      <div class="kpi"><span class="kpi-label">Device</span><span class="kpi-value mono">${escapeHtml(m.device)}</span></div>
      <div class="kpi"><span class="kpi-label">Total FPS</span><span class="kpi-value mono">${m.total_inference_fps.toFixed(1)}</span></div>
      <div class="kpi"><span class="kpi-label">Avg Latency</span><span class="kpi-value mono">${m.avg_latency_ms.toFixed(1)} ms</span></div>
      <div class="kpi"><span class="kpi-label">CPU</span><span class="kpi-value mono">${m.cpu_percent.toFixed(1)}%</span></div>
      <div class="kpi"><span class="kpi-label">Process RAM</span><span class="kpi-value mono">${m.memory_rss_mb.toFixed(0)} MB</span></div>
      <div class="kpi"><span class="kpi-label">GPU / MPS Mem</span><span class="kpi-value mono">${m.gpu_memory_mb != null ? `${m.gpu_memory_mb.toFixed(0)} MB` : "N/A"}</span></div>
    `;
    const camTable = $("metrics-cam-table");
    if (m.cameras && m.cameras.length > 0) {
      camTable.innerHTML = `
        <table class="data-table">
          <thead>
            <tr><th>Camera</th><th>Resolution</th><th>Source FPS</th><th>Infer FPS</th><th>Latency</th><th>Tracks</th><th>Intrusions</th><th>Frames</th></tr>
          </thead>
          <tbody>
            ${m.cameras
              .map(
                (c) => `
              <tr>
                <td class="mono">${escapeHtml(c.camera_id)}</td>
                <td class="mono">${c.frame_width}x${c.frame_height}</td>
                <td class="mono">${Number(c.source_fps || 0).toFixed(1)}</td>
                <td class="mono">${Number(c.inference_fps || 0).toFixed(1)}</td>
                <td class="mono">${Number(c.latency_ms || 0).toFixed(1)} ms</td>
                <td class="mono">${c.active_tracks}</td>
                <td class="mono">${c.active_intrusions}</td>
                <td class="mono">${c.frames_processed}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      `;
    } else {
      camTable.innerHTML = "";
    }
  } catch (err) {
    showToast(`Metrics error: ${err.message}`, "error");
  }
}

function renderCamerasTable() {
  const tbody = $("cameras-tbody");
  if (state.cameras.length === 0) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted">No cameras registered.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.cameras
    .map((c) => {
      const rt = c.runtime || {};
      return `
        <tr>
          <td class="mono">${escapeHtml(c.id)}</td>
          <td>${escapeHtml(c.name)}</td>
          <td class="mono">${escapeHtml(c.rtsp_url)}</td>
          <td><span class="badge ${(rt.status || "STOPPED").toLowerCase()}">${escapeHtml(rt.status || "STOPPED")}</span></td>
          <td class="mono">${c.rois.length}</td>
          <td class="mono">${Number(rt.inference_fps || 0).toFixed(1)}</td>
          <td class="mono">${Number(rt.latency_ms || 0).toFixed(0)} ms</td>
          <td class="mono">${c.total_events || 0}</td>
          <td class="section-controls">
            <button class="btn btn-xs btn-secondary" data-edit-cam="${escapeHtml(c.id)}">Edit</button>
            <button class="btn btn-xs btn-secondary" data-toggle-cam="${escapeHtml(c.id)}">${c.enabled ? "Disable" : "Enable"}</button>
            <button class="btn btn-xs btn-secondary" data-probe-cam="${escapeHtml(c.id)}">Probe</button>
            <button class="btn btn-xs btn-danger" data-del-cam="${escapeHtml(c.id)}">Delete</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("[data-edit-cam]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cam = state.cameras.find((x) => x.id === btn.dataset.editCam);
      if (!cam) return;
      openCameraModal(cam);
    });
  });

  tbody.querySelectorAll("[data-toggle-cam]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cam = state.cameras.find((x) => x.id === btn.dataset.toggleCam);
      if (!cam) return;
      await api.updateCamera(cam.id, { enabled: !cam.enabled });
      await loadCameras();
    });
  });

  tbody.querySelectorAll("[data-probe-cam]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      showToast(`Probing ${btn.dataset.probeCam}...`);
      const res = await api.probeCamera(btn.dataset.probeCam);
      showToast(
        res.reachable
          ? `Online: ${res.width}x${res.height} @ ${res.fps}fps (${res.latency_ms}ms)`
          : `Unreachable: ${res.error}`,
        res.reachable ? "success" : "error"
      );
    });
  });

  tbody.querySelectorAll("[data-del-cam]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.deleteCamera(btn.dataset.delCam);
      showToast(`Deleted ${btn.dataset.delCam}`, "success");
      await loadCameras();
    });
  });
}

/* ---------------- Bootstrap & WebSocket ---------------- */

let cameraRefreshPromise = null;
let cameraRefreshQueued = false;

async function loadCameras() {
  if (cameraRefreshPromise) {
    cameraRefreshQueued = true;
    return cameraRefreshPromise;
  }
  cameraRefreshPromise = (async () => {
    try {
      do {
        cameraRefreshQueued = false;
        state.cameras = await api.listCameras();
        const flt = $("flt-camera");
        const prev = flt.value;
        flt.innerHTML =
          `<option value="">All Cameras</option>` +
          state.cameras.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join("");
        if (prev) flt.value = prev;

        renderCameraGrid();
        if (state.activeTab === "cameras") renderCamerasTable();
        if (state.activeTab === "roi") syncRoiCameraSelect();
      } while (cameraRefreshQueued);
    } finally {
      cameraRefreshPromise = null;
    }
  })();
  return cameraRefreshPromise;
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/events`);
  state.ws = ws;

  ws.onopen = () => {
    $("ws-dot").classList.add("online");
    $("ws-label").textContent = "LIVE";
  };

  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "telemetry" && msg.metrics) {
        updateTelemetryDom(msg.metrics);
      } else if (msg.type === "intrusion_event" && msg.event) {
        pushAlertToFeed(msg.event);
      }
    } catch {
      // Ignore malformed frame
    }
  };

  ws.onclose = () => {
    $("ws-dot").classList.remove("online");
    $("ws-label").textContent = "RECONNECTING";
    setTimeout(connectWebSocket, 1500);
  };
}

async function openCameraModal(existingCam = null) {
  state.editingCameraId = existingCam ? existingCam.id : null;
  $("probe-result").textContent = "";
  $("modal-camera-title").textContent = existingCam ? `Edit Camera: ${existingCam.id}` : "Register RTSP Camera";
  $("btn-save-camera").textContent = existingCam ? "Save Changes" : "Register Camera";
  $("cam-id").value = existingCam ? existingCam.id : "";
  $("cam-id").disabled = Boolean(existingCam);
  $("cam-name").value = existingCam ? existingCam.name : "";
  $("cam-url").value = existingCam ? existingCam.rtsp_url : "";
  $("cam-conf").value = existingCam ? existingCam.confidence_threshold : 0.42;
  $("cam-fps").value = existingCam ? existingCam.target_fps : 15;

  const quick = $("quick-streams");
  quick.innerHTML = "";
  quick.classList.add("hidden");
  if (!existingCam) {
    try {
      const vids = await api.listVideos();
      if (vids.items && vids.items.length > 0) {
        quick.classList.remove("hidden");
        quick.innerHTML =
          `<span class="muted small">Local RTSP:</span>` +
          vids.items
            .map(
              (v) =>
                `<button type="button" class="chip-btn mono" data-pick-url="${escapeHtml(v.rtsp_url)}" data-pick-name="${escapeHtml(v.stream_name)}">${escapeHtml(v.stream_name)}</button>`
            )
            .join("");
        quick.querySelectorAll("[data-pick-url]").forEach((btn) => {
          btn.addEventListener("click", () => {
            $("cam-url").value = btn.dataset.pickUrl;
            if (!$("cam-id").value) $("cam-id").value = `cam_${btn.dataset.pickName}`.slice(0, 64);
            if (!$("cam-name").value) $("cam-name").value = btn.dataset.pickName.replaceAll("_", " ");
          });
        });
      }
    } catch {
      // Optional quick-fill helper
    }
  }
  $("modal-camera").classList.remove("hidden");
}

const MAX_CONCURRENT_UPLOADS = 2;
let pendingUploadFiles = [];

function wireDropzone(dropzoneEl, fileInputEl, onFiles) {
  dropzoneEl.addEventListener("click", () => fileInputEl.click());
  dropzoneEl.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzoneEl.classList.add("dragover");
  });
  dropzoneEl.addEventListener("dragleave", () => dropzoneEl.classList.remove("dragover"));
  dropzoneEl.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzoneEl.classList.remove("dragover");
    if (e.dataTransfer?.files?.length) onFiles(Array.from(e.dataTransfer.files));
  });
  fileInputEl.addEventListener("change", () => {
    if (fileInputEl.files?.length) onFiles(Array.from(fileInputEl.files));
    fileInputEl.value = "";
  });
}

function formatSizeMb(bytes) {
  const mb = (bytes || 0) / (1024 * 1024);
  return mb >= 10 ? `${mb.toFixed(0)} MB` : `${mb.toFixed(1)} MB`;
}

function isJobActive(job) {
  return job.status === "queued" || job.status === "uploading" || job.status === "processing";
}

function hasActiveUploads() {
  return state.uploadJobs.some(isJobActive);
}

function formatJobStatusText(job) {
  if (job.status === "queued") return "Queued";
  if (job.status === "uploading") return `Uploading ${job.percent}%`;
  if (job.status === "processing") return "Starting RTSP...";
  if (job.status === "done") return "Ready";
  return "Failed";
}

function renderUploadJobHtml(job) {
  return `
    <div class="upload-job-row ${escapeHtml(job.status)}" data-job-row="${job.id}">
      <div class="upload-job-top">
        <span class="upload-job-name" title="${escapeHtml(job.filename)}">${escapeHtml(job.filename)}</span>
        <span class="upload-job-meta mono" data-job-meta="${job.id}">
          ${formatSizeMb(job.sizeBytes)} · ${formatJobStatusText(job)}
        </span>
      </div>
      <div class="upload-job-track">
        <div class="upload-job-fill" data-job-bar="${job.id}" style="width: ${job.percent}%"></div>
      </div>
      ${job.error ? `<div class="upload-job-err">${escapeHtml(job.error)}</div>` : ""}
    </div>
  `;
}

function updateUploadSummaryIndicators() {
  const jobs = state.uploadJobs;
  const pill = $("btn-upload-jobs");
  const tray = $("upload-tray");
  if (jobs.length === 0) {
    pill.classList.add("hidden");
    state.uploadTrayOpen = false;
    tray.classList.add("hidden");
    return;
  }

  const activeJobs = jobs.filter(isJobActive);
  const doneCount = jobs.filter((j) => j.status === "done").length;
  const errCount = jobs.filter((j) => j.status === "error").length;

  pill.classList.remove("hidden", "active", "done", "has-errors");
  if (activeJobs.length > 0) {
    const avgPct = Math.round(
      activeJobs.reduce((acc, j) => acc + (j.percent || 0), 0) / activeJobs.length
    );
    pill.classList.add("active");
    $("upload-pill-text").textContent = `Uploading ${activeJobs.length}/${jobs.length} · ${avgPct}%`;
  } else if (errCount > 0) {
    pill.classList.add("has-errors");
    $("upload-pill-text").textContent = `Uploads: ${doneCount} ready, ${errCount} failed`;
  } else {
    pill.classList.add("done");
    $("upload-pill-text").textContent = `Uploads: ${doneCount} ready`;
  }

  $("upload-tray-summary").textContent =
    activeJobs.length > 0
      ? `${activeJobs.length} active · ${doneCount} ready`
      : `${doneCount} ready${errCount ? ` · ${errCount} failed` : ""}`;
  tray.classList.toggle("hidden", !state.uploadTrayOpen);
}

function updateUploadJobProgressDom(job) {
  document.querySelectorAll(`[data-job-bar="${job.id}"]`).forEach((el) => {
    el.style.width = `${job.percent}%`;
  });
  document.querySelectorAll(`[data-job-meta="${job.id}"]`).forEach((el) => {
    el.textContent = `${formatSizeMb(job.sizeBytes)} · ${formatJobStatusText(job)}`;
  });
  updateUploadSummaryIndicators();
}

function renderUploadQueueUI() {
  const jobs = state.uploadJobs;
  const html = jobs.length ? jobs.map(renderUploadJobHtml).join("") : "";
  $("upload-tray-list").innerHTML = html;
  $("modal-upload-jobs").innerHTML = html;
  $("modal-upload-bg-section").classList.toggle("hidden", jobs.length === 0);
  updateUploadSummaryIndicators();
}

function clearFinishedUploadJobs() {
  state.uploadJobs = state.uploadJobs.filter(isJobActive);
  renderUploadQueueUI();
}

function syncUploadDraftDisplay() {
  const dropLabel = $("upload-drop-label");
  const draftBar = $("upload-draft-actions");
  const camNameInput = $("upload-cam-name");
  if (camNameInput) {
    const multi = pendingUploadFiles.length > 1;
    camNameInput.disabled = multi;
    camNameInput.placeholder = multi ? "Auto-derived from each video filename" : "e.g. Gate Camera";
  }
  if (pendingUploadFiles.length === 0) {
    dropLabel.innerHTML = `<strong>Drop video file(s) here</strong> or <span class="link-accent">click to select</span>`;
    draftBar.classList.add("hidden");
    return;
  }
  const shown = pendingUploadFiles.slice(0, 3).map((f) => f.name).join(", ");
  const extra = pendingUploadFiles.length > 3 ? ` (+${pendingUploadFiles.length - 3} more)` : "";
  dropLabel.textContent =
    pendingUploadFiles.length === 1
      ? `Selected: ${shown}`
      : `Selected ${pendingUploadFiles.length} files: ${shown}${extra}`;
  const totalBytes = pendingUploadFiles.reduce((acc, f) => acc + (f.size || 0), 0);
  $("upload-draft-count").textContent = `${pendingUploadFiles.length} file${pendingUploadFiles.length === 1 ? "" : "s"} · ${formatSizeMb(totalBytes)}`;
  draftBar.classList.remove("hidden");
}

function enqueueBackgroundUploads(files, opts = {}) {
  if (!files || files.length === 0) return;
  state.focusedCameraId = null;

  for (const file of files) {
    state.uploadJobSeq += 1;
    state.uploadJobs.unshift({
      id: state.uploadJobSeq,
      file,
      filename: file.name,
      sizeBytes: file.size || 0,
      opts: {
        ...opts,
        camera_name: files.length === 1 ? opts.camera_name : undefined,
      },
      status: "queued",
      percent: 0,
      rtspUrl: null,
      error: null,
    });
  }

  // Keep all active jobs plus up to 24 recent completed/failed jobs
  const active = state.uploadJobs.filter(isJobActive);
  const finished = state.uploadJobs.filter((j) => !isJobActive(j)).slice(0, 24);
  state.uploadJobs = [...active, ...finished];

  renderUploadQueueUI();
  showToast(
    `Uploading ${files.length} video${files.length === 1 ? "" : "s"} in background — you can close the window`,
    "info"
  );
  pumpUploadQueue();
}

function pumpUploadQueue() {
  while (state.uploadWorkersActive < MAX_CONCURRENT_UPLOADS) {
    const nextJob = [...state.uploadJobs].reverse().find((j) => j.status === "queued");
    if (!nextJob) break;
    nextJob.status = "uploading";
    state.uploadWorkersActive += 1;
    renderUploadQueueUI();

    (async (job) => {
      try {
        const res = await api.uploadVideo(job.file, job.opts, (prog) => {
          job.percent = prog.percent;
          job.status = prog.processing ? "processing" : "uploading";
          updateUploadJobProgressDom(job);
        });
        job.status = "done";
        job.percent = 100;
        job.rtspUrl = res.video.rtsp_url;
        renderUploadQueueUI();
        showToast(`Ready: "${res.video.filename}" -> ${res.video.rtsp_url}`, "success");
        state.focusedCameraId = null;
        await loadCameras();
        if (state.activeTab === "cameras") await refreshSimulator();
      } catch (err) {
        job.status = "error";
        job.error = err.message;
        renderUploadQueueUI();
        showToast(`Failed ${job.filename}: ${err.message}`, "error");
      } finally {
        state.uploadWorkersActive -= 1;
        pumpUploadQueue();
      }
    })(nextJob);
  }
}

function initBindings() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("grid-cols").addEventListener("change", () => {
    renderCameraGrid();
  });

  $("btn-exit-focus").addEventListener("click", () => {
    state.focusedCameraId = null;
    renderCameraGrid();
  });

  $("btn-dismiss-banner").addEventListener("click", () => {
    $("alert-banner").classList.add("hidden");
  });

  $("btn-clear-feed").addEventListener("click", () => {
    state.alertFeed = [];
    renderAlertFeed();
  });

  const triggerDemo = async () => {
    const btn = $("btn-demo");
    btn.disabled = true;
    btn.textContent = "Starting...";
    try {
      state.focusedCameraId = null;
      await api.loadDemoPreset();
      showToast("Demo RTSP streams and cameras started", "success");
      await loadCameras();
    } catch (err) {
      showToast(`Demo load failed: ${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Load Demo Streams";
    }
  };

  $("btn-demo").addEventListener("click", triggerDemo);
  $("btn-empty-demo").addEventListener("click", triggerDemo);
  $("btn-empty-add-cam").addEventListener("click", () => openCameraModal(null));

  const openUploadModal = () => {
    pendingUploadFiles = [];
    syncUploadDraftDisplay();
    $("upload-cam-name").value = "";
    $("upload-status").textContent = "";
    renderUploadQueueUI();
    $("modal-upload").classList.remove("hidden");
  };

  $("btn-upload-video").addEventListener("click", openUploadModal);
  $("btn-lib-upload").addEventListener("click", openUploadModal);

  $("btn-upload-jobs").addEventListener("click", () => {
    state.uploadTrayOpen = !state.uploadTrayOpen;
    updateUploadSummaryIndicators();
  });
  $("btn-tray-close").addEventListener("click", () => {
    state.uploadTrayOpen = false;
    updateUploadSummaryIndicators();
  });
  $("btn-tray-add").addEventListener("click", () => {
    state.uploadTrayOpen = false;
    updateUploadSummaryIndicators();
    openUploadModal();
  });
  $("btn-tray-clear").addEventListener("click", clearFinishedUploadJobs);
  $("btn-modal-clear-done").addEventListener("click", clearFinishedUploadJobs);

  $("btn-upload-clear-draft").addEventListener("click", () => {
    pendingUploadFiles = [];
    syncUploadDraftDisplay();
  });

  wireDropzone($("dropzone-empty"), $("empty-file-input"), (files) => {
    enqueueBackgroundUploads(files, { auto_stream: true, auto_register_camera: true });
  });

  wireDropzone($("dropzone-modal"), $("upload-file-input"), (files) => {
    const seen = new Set(pendingUploadFiles.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
    for (const f of files) {
      const key = `${f.name}:${f.size}:${f.lastModified}`;
      if (!seen.has(key)) {
        pendingUploadFiles.push(f);
        seen.add(key);
      }
    }
    syncUploadDraftDisplay();
  });

  $("form-upload-video").addEventListener("submit", (e) => {
    e.preventDefault();
    if (pendingUploadFiles.length === 0) {
      showToast("Please select or drop at least one video file", "error");
      return;
    }
    const filesToUpload = [...pendingUploadFiles];
    const opts = {
      auto_stream: true,
      auto_register_camera: $("upload-auto-cam").checked,
      camera_name: $("upload-cam-name").value.trim() || undefined,
      confidence_threshold: Number($("upload-conf").value),
      target_fps: Number($("upload-fps").value),
    };
    pendingUploadFiles = [];
    syncUploadDraftDisplay();
    $("upload-cam-name").value = "";
    // Immediately move to background and close modal so user can continue working freely
    $("modal-upload").classList.add("hidden");
    enqueueBackgroundUploads(filesToUpload, opts);
  });

  // Closing any modal only hides the dialog and never cancels active background uploads
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.close).classList.add("hidden"));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("mousedown", (e) => {
      if (e.target === backdrop) backdrop.classList.add("hidden");
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".modal-backdrop:not(.hidden)").forEach((m) => m.classList.add("hidden"));
      if (state.uploadTrayOpen) {
        state.uploadTrayOpen = false;
        updateUploadSummaryIndicators();
      }
    }
  });

  window.addEventListener("beforeunload", (e) => {
    if (hasActiveUploads()) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  $("btn-add-cam").addEventListener("click", () => openCameraModal(null));

  $("btn-probe-url").addEventListener("click", async () => {
    const url = $("cam-url").value.trim();
    if (!url) return;
    $("probe-result").textContent = "Probing RTSP stream...";
    try {
      const res = await api.probeUrl(url);
      $("probe-result").textContent = res.reachable
        ? `Reachable: ${res.width}x${res.height} @ ${res.fps}fps (${res.latency_ms}ms)`
        : `Failed: ${res.error}`;
    } catch (err) {
      $("probe-result").textContent = `Error: ${err.message}`;
    }
  });

  $("form-add-camera").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      if (state.editingCameraId) {
        await api.updateCamera(state.editingCameraId, {
          name: $("cam-name").value.trim(),
          rtsp_url: $("cam-url").value.trim(),
          confidence_threshold: Number($("cam-conf").value),
          target_fps: Number($("cam-fps").value),
        });
        showToast(`Updated ${state.editingCameraId}`, "success");
      } else {
        await api.createCamera({
          id: $("cam-id").value.trim(),
          name: $("cam-name").value.trim(),
          rtsp_url: $("cam-url").value.trim(),
          confidence_threshold: Number($("cam-conf").value),
          target_fps: Number($("cam-fps").value),
          enabled: true,
          rois: [],
        });
        showToast("Camera registered", "success");
      }
      $("modal-camera").classList.add("hidden");
      await loadCameras();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // RoI Editor
  roiEditor = new RoiCanvasEditor($("roi-canvas"), (pts) => {
    $("roi-points-json").value = JSON.stringify(pts, null, 2);
  });

  $("roi-camera-select").addEventListener("change", loadSelectedCameraIntoRoiEditor);
  $("btn-roi-refresh").addEventListener("click", loadSelectedCameraIntoRoiEditor);
  $("btn-roi-new").addEventListener("click", startNewRoiDraft);
  $("roi-coord-mode").addEventListener("change", (e) => {
    roiEditor.setCoordMode(e.target.value);
  });

  $("btn-mode-poly").addEventListener("click", () => {
    roiEditor.setMode("polygon");
    $("btn-mode-poly").className = "btn btn-xs btn-primary";
    $("btn-mode-rect").className = "btn btn-xs btn-secondary";
  });

  $("btn-mode-rect").addEventListener("click", () => {
    roiEditor.setMode("rectangle");
    $("btn-mode-rect").className = "btn btn-xs btn-primary";
    $("btn-mode-poly").className = "btn btn-xs btn-secondary";
  });

  $("btn-roi-undo").addEventListener("click", () => {
    roiEditor.undoLastPoint();
  });

  $("btn-roi-finish").addEventListener("click", () => {
    roiEditor.render();
    $("roi-points-json").value = JSON.stringify(roiEditor.draftPoints, null, 2);
  });

  $("btn-roi-clear-draft").addEventListener("click", () => {
    roiEditor.clearDraft();
    $("roi-points-json").value = "[]";
  });

  $("roi-points-json").addEventListener("input", () => {
    try {
      const pts = JSON.parse($("roi-points-json").value);
      if (Array.isArray(pts)) roiEditor.setDraftPoints(pts);
    } catch {
      // Wait until JSON is complete
    }
  });

  $("roi-form").addEventListener("submit", (e) => {
    e.preventDefault();
    try {
      const points = JSON.parse($("roi-points-json").value);
      const classes = Array.from($("roi-classes").querySelectorAll("input:checked")).map((c) => c.value);
      const zone = {
        id: $("roi-id").value.trim(),
        name: $("roi-name").value.trim(),
        shape: roiEditor.mode === "rectangle" ? "rectangle" : "polygon",
        coord_mode: $("roi-coord-mode").value,
        points,
        allowed_classes: classes.length ? classes : ["person"],
        anchor_strategy: $("roi-anchor").value,
        dwell_seconds: Number($("roi-dwell").value),
        min_overlap_ratio: Number($("roi-overlap").value),
        enter_debounce_frames: Number($("roi-debounce").value),
        exit_grace_seconds: Number($("roi-exit-grace").value),
        enabled: true,
      };
      const idx = state.roiDraftZones.findIndex((r) => r.id === zone.id);
      if (idx >= 0) state.roiDraftZones[idx] = zone;
      else state.roiDraftZones.push(zone);
      state.selectedRoiId = zone.id;
      roiEditor.clearDraft();
      roiEditor.setRois(state.roiDraftZones, zone.id);
      renderRoiList();
      showToast(`Zone "${zone.name}" staged — click "Save to Camera" to apply`);
    } catch (err) {
      showToast(`Invalid RoI JSON: ${err.message}`, "error");
    }
  });

  $("btn-roi-save-all").addEventListener("click", async () => {
    const camId = $("roi-camera-select").value;
    if (!camId) return;
    try {
      await api.replaceRois(camId, state.roiDraftZones);
      showToast(`Saved ${state.roiDraftZones.length} RoI(s) to ${camId}`, "success");
      await loadCameras();
    } catch (err) {
      showToast(`Save failed: ${err.message}`, "error");
    }
  });

  // Events tab
  ["flt-camera", "flt-type", "flt-category", "flt-class"].forEach((id) => {
    $(id).addEventListener("change", () => refreshEvents(true));
  });
  $("flt-roi").addEventListener("change", () => refreshEvents(true));
  $("btn-events-refresh").addEventListener("click", () => refreshEvents(false));
  $("btn-events-prev").addEventListener("click", () => {
    state.eventsOffset = Math.max(0, state.eventsOffset - state.eventsLimit);
    refreshEvents(false);
  });
  $("btn-events-next").addEventListener("click", () => {
    if (state.eventsOffset + state.eventsLimit < state.eventsTotal) {
      state.eventsOffset += state.eventsLimit;
      refreshEvents(false);
    }
  });
  $("btn-events-clear").addEventListener("click", async () => {
    await api.clearEvents();
    showToast("Cleared event history", "success");
    await refreshEvents();
  });

  // Simulator & Config
  $("btn-sim-start").addEventListener("click", async () => {
    await api.simulatorStart();
    showToast("Local RTSP simulator started", "success");
    await refreshSimulator();
  });
  $("btn-sim-stop").addEventListener("click", async () => {
    await api.simulatorStop();
    showToast("Local RTSP simulator stopped");
    await refreshSimulator();
  });
  $("btn-metrics-refresh").addEventListener("click", refreshMetrics);

  $("btn-export-cfg").addEventListener("click", async () => {
    const cfg = await api.exportConfig();
    const blob = new Blob([JSON.stringify(cfg, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "cameras-export.json";
    a.click();
  });

  $("btn-import-cfg").addEventListener("click", () => {
    $("modal-import").classList.remove("hidden");
  });

  $("form-import-cfg").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api.importConfig($("import-payload").value);
      $("modal-import").classList.add("hidden");
      showToast("Config imported", "success");
      await loadCameras();
    } catch (err) {
      showToast(`Import error: ${err.message}`, "error");
    }
  });
}

(async function bootstrap() {
  initBindings();
  await loadCameras();
  await refreshEvents();
  connectWebSocket();
})();
