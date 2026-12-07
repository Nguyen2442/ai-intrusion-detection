/** Interactive HTML5 Canvas RoI editor supporting Polygon & Rectangle in normalized or pixel modes. */

export class RoiCanvasEditor {
  constructor(canvas, onDraftPointsChange) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.onDraftPointsChange = onDraftPointsChange;

    this.bgImage = null;
    this.rois = [];
    this.selectedRoiId = null;
    this.mode = "polygon"; // "polygon" | "rectangle"
    this.coordMode = "normalized"; // "normalized" | "pixel"
    this.nativeWidth = 960;
    this.nativeHeight = 540;
    this.draftPoints = [];
    this.dragStart = null;
    this.hoverPt = null;

    this.canvas.width = 960;
    this.canvas.height = 540;
    this._bindEvents();
    this.render();
  }

  setMode(mode) {
    this.mode = mode;
    this.draftPoints = [];
    this.dragStart = null;
    this.render();
  }

  setCoordMode(coordMode) {
    this.coordMode = coordMode === "pixel" ? "pixel" : "normalized";
    this.render();
  }

  setNativeSize(width, height) {
    if (width > 0 && height > 0) {
      this.nativeWidth = width;
      this.nativeHeight = height;
    }
  }

  setRois(rois, selectedRoiId = null) {
    this.rois = rois || [];
    this.selectedRoiId = selectedRoiId;
    this.render();
  }

  setDraftPoints(points) {
    this.draftPoints = (points || []).map(([x, y]) => [Number(x), Number(y)]);
    this.render();
  }

  clearDraft() {
    this.draftPoints = [];
    this.dragStart = null;
    this.onDraftPointsChange?.([]);
    this.render();
  }

  undoLastPoint() {
    if (this.draftPoints.length === 0) return;
    this.draftPoints.pop();
    this.onDraftPointsChange?.(this.draftPoints);
    this.render();
  }

  loadSnapshot(url) {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => {
        this.bgImage = img;
        this.canvas.width = img.naturalWidth || 960;
        this.canvas.height = img.naturalHeight || 540;
        if (!this.nativeWidth || this.nativeWidth === 960) {
          this.nativeWidth = this.canvas.width;
          this.nativeHeight = this.canvas.height;
        }
        this.render();
        resolve(true);
      };
      img.onerror = () => {
        this.bgImage = null;
        this.render();
        resolve(false);
      };
      img.src = url;
    });
  }

  _toCanvasPx(pt, coordMode) {
    const [x, y] = pt;
    if (coordMode === "pixel") {
      const refW = this.nativeWidth || this.canvas.width;
      const refH = this.nativeHeight || this.canvas.height;
      return [(x / refW) * this.canvas.width, (y / refH) * this.canvas.height];
    }
    return [x * this.canvas.width, y * this.canvas.height];
  }

  _eventToPoint(evt) {
    const rect = this.canvas.getBoundingClientRect();
    const nx = Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width));
    const ny = Math.max(0, Math.min(1, (evt.clientY - rect.top) / rect.height));
    if (this.coordMode === "pixel") {
      const refW = this.nativeWidth || this.canvas.width;
      const refH = this.nativeHeight || this.canvas.height;
      return [Math.round(nx * refW), Math.round(ny * refH)];
    }
    return [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
  }

  _bindEvents() {
    this.canvas.addEventListener("mousemove", (evt) => {
      const pt = this._eventToPoint(evt);
      this.hoverPt = pt;
      if (this.mode === "rectangle" && this.dragStart) {
        const [x0, y0] = this.dragStart;
        const [x1, y1] = pt;
        const lx = Math.min(x0, x1);
        const rx = Math.max(x0, x1);
        const ty = Math.min(y0, y1);
        const by = Math.max(y0, y1);
        this.draftPoints = [
          [lx, ty],
          [rx, ty],
          [rx, by],
          [lx, by],
        ];
        this.onDraftPointsChange?.(this.draftPoints);
      }
      this.render();
    });

    this.canvas.addEventListener("mousedown", (evt) => {
      const pt = this._eventToPoint(evt);
      if (this.mode === "rectangle") {
        this.dragStart = pt;
        this.draftPoints = [pt, pt];
      } else {
        this.draftPoints.push(pt);
        this.onDraftPointsChange?.(this.draftPoints);
      }
      this.render();
    });

    this.canvas.addEventListener("mouseup", () => {
      if (this.mode === "rectangle" && this.dragStart) {
        this.dragStart = null;
        this.onDraftPointsChange?.(this.draftPoints);
        this.render();
      }
    });

    this.canvas.addEventListener("dblclick", () => {
      if (this.mode === "polygon" && this.draftPoints.length >= 3) {
        this.onDraftPointsChange?.(this.draftPoints);
        this.render();
      }
    });
  }

  render() {
    const { ctx, canvas } = this;
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    if (this.bgImage) {
      ctx.drawImage(this.bgImage, 0, 0, w, h);
    } else {
      ctx.fillStyle = "#08090b";
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "#767c87";
      ctx.font = '14px "IBM Plex Sans", sans-serif';
      ctx.textAlign = "center";
      ctx.fillText("No camera snapshot available yet — start stream or refresh", w / 2, h / 2);
      ctx.textAlign = "left";
    }

    // Existing saved RoIs
    for (const roi of this.rois) {
      if (!roi.points || roi.points.length < 3) continue;
      const mode = roi.coord_mode || "normalized";
      const isSelected = roi.id === this.selectedRoiId;
      ctx.save();
      ctx.beginPath();
      roi.points.forEach((pt, idx) => {
        const [px, py] = this._toCanvasPx(pt, mode);
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = isSelected ? "rgba(229, 154, 40, 0.22)" : "rgba(40, 180, 99, 0.14)";
      ctx.strokeStyle = isSelected ? "#f0ab3d" : "#28b463";
      ctx.lineWidth = isSelected ? 2.5 : 2;
      ctx.fill();
      ctx.stroke();

      const [lx, ly] = this._toCanvasPx(roi.points[0], mode);
      ctx.fillStyle = isSelected ? "#f6c973" : "#7ee2a8";
      ctx.font = '600 13px "JetBrains Mono", monospace';
      ctx.fillText(roi.name || roi.id, lx + 6, Math.max(18, ly - 6));
      ctx.restore();
    }

    // Active draft shape
    if (this.draftPoints.length > 0) {
      ctx.save();
      ctx.beginPath();
      this.draftPoints.forEach((pt, idx) => {
        const [px, py] = this._toCanvasPx(pt, this.coordMode);
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      if (this.mode === "polygon" && this.hoverPt && !this.dragStart) {
        const [hx, hy] = this._toCanvasPx(this.hoverPt, this.coordMode);
        ctx.lineTo(hx, hy);
      }
      if (this.draftPoints.length >= 3) {
        ctx.closePath();
        ctx.fillStyle = "rgba(245, 158, 11, 0.22)";
        ctx.fill();
      }
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 2.5;
      ctx.stroke();

      for (const pt of this.draftPoints) {
        const [px, py] = this._toCanvasPx(pt, this.coordMode);
        ctx.beginPath();
        ctx.arc(px, py, 5, 0, Math.PI * 2);
        ctx.fillStyle = "#fbbf24";
        ctx.fill();
      }
      ctx.restore();
    }
  }
}
