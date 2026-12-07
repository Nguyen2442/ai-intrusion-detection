/** Interactive HTML5 Canvas RoI editor supporting Polygon click-drawing & Rectangle drag. */

export class RoiCanvasEditor {
  constructor(canvas, onDraftPointsChange) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.onDraftPointsChange = onDraftPointsChange;

    this.bgImage = null;
    this.rois = [];
    this.selectedRoiId = null;
    this.mode = "polygon"; // "polygon" | "rectangle"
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

  loadSnapshot(url) {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => {
        this.bgImage = img;
        this.canvas.width = img.naturalWidth || 960;
        this.canvas.height = img.naturalHeight || 540;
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

  _toNorm(evt) {
    const rect = this.canvas.getBoundingClientRect();
    const x = Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (evt.clientY - rect.top) / rect.height));
    return [Number(x.toFixed(4)), Number(y.toFixed(4))];
  }

  _bindEvents() {
    this.canvas.addEventListener("mousemove", (evt) => {
      const pt = this._toNorm(evt);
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
      const pt = this._toNorm(evt);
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
      ctx.fillStyle = "#090d14";
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "#64748b";
      ctx.font = "16px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("No camera snapshot available yet — start stream or refresh", w / 2, h / 2);
      ctx.textAlign = "left";
    }

    // Existing saved RoIs
    for (const roi of this.rois) {
      if (!roi.points || roi.points.length < 3) continue;
      const isSelected = roi.id === this.selectedRoiId;
      ctx.save();
      ctx.beginPath();
      roi.points.forEach(([nx, ny], idx) => {
        const px = nx * w;
        const py = ny * h;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = isSelected ? "rgba(59, 130, 246, 0.24)" : "rgba(34, 197, 94, 0.16)";
      ctx.strokeStyle = isSelected ? "#60a5fa" : "#22c55e";
      ctx.lineWidth = isSelected ? 3 : 2;
      ctx.fill();
      ctx.stroke();

      const [lx, ly] = roi.points[0];
      ctx.fillStyle = isSelected ? "#93c5fd" : "#86efac";
      ctx.font = "bold 14px sans-serif";
      ctx.fillText(roi.name || roi.id, lx * w + 6, Math.max(18, ly * h - 6));
      ctx.restore();
    }

    // Active draft shape
    if (this.draftPoints.length > 0) {
      ctx.save();
      ctx.beginPath();
      this.draftPoints.forEach(([nx, ny], idx) => {
        const px = nx * w;
        const py = ny * h;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      if (this.mode === "polygon" && this.hoverPt && !this.dragStart) {
        ctx.lineTo(this.hoverPt[0] * w, this.hoverPt[1] * h);
      }
      if (this.draftPoints.length >= 3) {
        ctx.closePath();
        ctx.fillStyle = "rgba(245, 158, 11, 0.22)";
        ctx.fill();
      }
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 2.5;
      ctx.stroke();

      for (const [nx, ny] of this.draftPoints) {
        ctx.beginPath();
        ctx.arc(nx * w, ny * h, 5, 0, Math.PI * 2);
        ctx.fillStyle = "#fbbf24";
        ctx.fill();
      }
      ctx.restore();
    }
  }
}
