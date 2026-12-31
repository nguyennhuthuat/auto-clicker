"use strict";

/* Live, interactive screen map. Draws only when something changed or is animating. */
class ScreenMap {
  static PADDING = 10;
  static PIN_RADIUS = 10;
  static HIT_RADIUS = 15;
  static DRAG_THRESHOLD = 4;
  static RIPPLE_MS = 700;

  constructor(canvas, readout, { onAdd, onMove }) {
    this.canvas = canvas;
    this.readout = readout;
    this.ctx = canvas.getContext("2d");
    this.onAdd = onAdd;
    this.onMove = onMove;

    this.screen = { x: 0, y: 0, width: 1920, height: 1080 };
    this.config = null;
    this.telemetry = null;
    this.locked = true;

    this.size = { width: 0, height: 0 };
    this.ratio = 1;
    this.view = { scale: 1, left: 0, top: 0 };
    this.cursor = null; // eased towards telemetry.current_pos
    this.ripples = [];
    this.clickSeq = null;
    this.press = null; // {index, startX, startY, dragged, moved, point}
    this.dropped = null; // {index, x, y} until the server confirms the new position
    this.hoverIndex = -1;
    this.frame = 0;
    this.lastFrameAt = 0;
    this.reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

    this.refreshColors();
    new ResizeObserver(() => this.resize()).observe(canvas);
    canvas.addEventListener("pointerdown", (e) => this.pointerDown(e));
    canvas.addEventListener("pointermove", (e) => this.pointerMove(e));
    canvas.addEventListener("pointerup", (e) => this.pointerUp(e));
    canvas.addEventListener("pointercancel", () => this.cancelPress());
    canvas.addEventListener("pointerleave", () => this.pointerLeave());
  }

  /* ---- Inputs from the app ---- */
  refreshColors() {
    const css = getComputedStyle(document.documentElement);
    const read = (name) => css.getPropertyValue(`--${name}`).trim();
    this.colors = {
      bg: read("map-bg"), grid: read("map-grid"), frame: read("map-frame"),
      text: read("text"), muted: read("muted"), surface: read("surface"),
      emerald: read("emerald"), emeraldSoft: read("emerald-soft"), onBright: read("on-bright"),
      indigo: read("indigo-text"), indigoSoft: read("indigo-soft"),
      amber: read("amber"), rose: read("rose"),
    };
    this.font = read("sans");
    this.requestDraw();
  }

  setState(screen, config, locked) {
    this.screen = screen;
    this.config = config;
    this.locked = locked;
    this.canvas.classList.toggle("locked", locked);
    if (locked) this.cancelPress();
    this.layout();
    this.requestDraw();
  }

  setTelemetry(telemetry) {
    this.telemetry = telemetry;
    const seq = telemetry.last_click_seq;
    // The first snapshot only sets the baseline; the engine restarts at 0 on each run.
    if (this.clickSeq !== null && seq > 0 && seq !== this.clickSeq && telemetry.last_click_pos) {
      this.ripples.push({ pos: telemetry.last_click_pos, at: performance.now() });
      if (this.ripples.length > 12) this.ripples.shift();
    }
    this.clickSeq = seq;
    this.requestDraw();
  }

  clearDropped() {
    this.dropped = null;
    this.requestDraw();
  }

  /* ---- Geometry ---- */
  resize() {
    const { clientWidth, clientHeight } = this.canvas;
    const ratio = window.devicePixelRatio || 1;
    this.size = { width: clientWidth, height: clientHeight };
    this.canvas.width = Math.max(1, Math.round(clientWidth * ratio));
    this.canvas.height = Math.max(1, Math.round(clientHeight * ratio));
    this.ratio = ratio;
    this.layout();
    this.draw(performance.now()); // resizing blanks the canvas; repaint in the same frame
  }

  layout() {
    const pad = ScreenMap.PADDING;
    const { width, height } = this.size;
    const scale = Math.max(0.001, Math.min(
      (width - pad * 2) / this.screen.width,
      (height - pad * 2) / this.screen.height,
    ));
    this.view = {
      scale,
      left: (width - this.screen.width * scale) / 2,
      top: (height - this.screen.height * scale) / 2,
    };
  }

  toCanvas(x, y) {
    return [
      this.view.left + (x - this.screen.x) * this.view.scale,
      this.view.top + (y - this.screen.y) * this.view.scale,
    ];
  }

  toScreen(cx, cy) {
    const { x, y, width, height } = this.screen;
    const clamp = (value, low, high) => Math.max(low, Math.min(high, Math.round(value)));
    return [
      clamp(x + (cx - this.view.left) / this.view.scale, x, x + width - 1),
      clamp(y + (cy - this.view.top) / this.view.scale, y, y + height - 1),
    ];
  }

  insideFrame(cx, cy) {
    const { left, top, scale } = this.view;
    return cx >= left && cy >= top
      && cx <= left + this.screen.width * scale && cy <= top + this.screen.height * scale;
  }

  points() {
    const saved = this.config ? this.config.saved_points : [];
    const moved = this.press?.moved ? { index: this.press.index, ...this.press.point } : this.dropped;
    return moved ? saved.map((p, i) => (i === moved.index ? { ...p, x: moved.x, y: moved.y } : p)) : saved;
  }

  hitTest(cx, cy) {
    let best = -1;
    let bestDistance = ScreenMap.HIT_RADIUS;
    this.points().forEach((point, index) => {
      const [px, py] = this.toCanvas(point.x, point.y);
      const distance = Math.hypot(px - cx, py - cy);
      if (distance <= bestDistance) { best = index; bestDistance = distance; }
    });
    return best;
  }

  /* ---- Pointer interaction ---- */
  localPosition(event) {
    const box = this.canvas.getBoundingClientRect();
    return [event.clientX - box.left, event.clientY - box.top];
  }

  pointerDown(event) {
    if (this.locked || event.button !== 0 || !this.config) return;
    const [cx, cy] = this.localPosition(event);
    const index = this.hitTest(cx, cy);
    if (index < 0 && !this.insideFrame(cx, cy)) return;
    this.canvas.setPointerCapture(event.pointerId);
    this.press = { index, startX: cx, startY: cy, dragged: false, moved: false, point: null };
  }

  pointerMove(event) {
    const [cx, cy] = this.localPosition(event);
    const press = this.press;
    if (press) {
      if (Math.hypot(cx - press.startX, cy - press.startY) > ScreenMap.DRAG_THRESHOLD) {
        press.dragged = true;
      }
      if (press.index >= 0 && press.dragged) {
        const [x, y] = this.toScreen(cx, cy);
        press.moved = true;
        press.point = { x, y };
        this.canvas.classList.add("dragging");
      }
    }
    const hover = this.locked ? -1 : (press ? press.index : this.hitTest(cx, cy));
    if (hover !== this.hoverIndex) {
      this.hoverIndex = hover;
      this.canvas.classList.toggle("over-pin", hover >= 0);
    }
    this.showReadout(cx, cy);
    this.requestDraw();
  }

  pointerUp(event) {
    const press = this.press;
    if (!press) return;
    this.press = null;
    this.canvas.classList.remove("dragging");
    const [cx, cy] = this.localPosition(event);
    if (press.moved) {
      this.dropped = { index: press.index, ...press.point };
      this.onMove(press.index, press.point.x, press.point.y);
    } else if (press.index < 0 && !press.dragged && this.insideFrame(cx, cy)) {
      this.onAdd(...this.toScreen(cx, cy));
    }
    this.requestDraw();
  }

  cancelPress() {
    this.press = null;
    this.canvas.classList.remove("dragging");
    this.requestDraw();
  }

  pointerLeave() {
    if (this.press) return;
    this.hoverIndex = -1;
    this.canvas.classList.remove("over-pin");
    this.readout.hidden = true;
    this.requestDraw();
  }

  showReadout(cx, cy) {
    const visible = this.insideFrame(cx, cy) || Boolean(this.press?.moved);
    this.readout.hidden = !visible;
    if (!visible) return;
    const [x, y] = this.toScreen(cx, cy);
    this.readout.textContent = `${x}, ${y}`;
    const { offsetWidth, offsetHeight } = this.readout;
    const left = cx + 16 + offsetWidth > this.size.width ? cx - 12 - offsetWidth : cx + 16;
    const top = cy + 18 + offsetHeight > this.size.height ? cy - 12 - offsetHeight : cy + 18;
    this.readout.style.transform = `translate(${Math.max(0, left)}px, ${Math.max(0, top)}px)`;
  }

  /* ---- Rendering ---- */
  requestDraw() {
    if (!this.frame) {
      this.frame = requestAnimationFrame((now) => {
        this.frame = 0;
        this.draw(now);
      });
    }
  }

  draw(now) {
    const { ctx, size } = this;
    if (!this.config || size.width < 30 || size.height < 30) return;
    const elapsed = Math.min(100, now - this.lastFrameAt);
    this.lastFrameAt = now;

    ctx.setTransform(this.ratio, 0, 0, this.ratio, 0, 0);
    ctx.clearRect(0, 0, size.width, size.height);
    ctx.save();
    this.drawScreen();
    this.drawTargetArea();
    ctx.restore();
    this.drawPath(now);
    this.drawPins();
    const rippling = this.drawRipples(now);
    const easing = this.drawCursor(elapsed);
    const travelling = this.telemetry?.running && !this.telemetry.paused && !this.reducedMotion.matches;
    if (rippling || easing || travelling) this.requestDraw();
  }

  /* Paints the frame and leaves the context clipped to it. */
  drawScreen() {
    const { ctx, colors, view, screen } = this;
    const width = screen.width * view.scale;
    const height = screen.height * view.scale;
    ctx.beginPath();
    ctx.roundRect(view.left, view.top, width, height, 6);
    ctx.fillStyle = colors.bg;
    ctx.fill();
    ctx.strokeStyle = colors.frame;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.clip();

    ctx.beginPath();
    const step = 100 * view.scale < 14 ? 200 : 100;
    for (let x = step; x < screen.width; x += step) {
      ctx.moveTo(view.left + x * view.scale, view.top);
      ctx.lineTo(view.left + x * view.scale, view.top + height);
    }
    for (let y = step; y < screen.height; y += step) {
      ctx.moveTo(view.left, view.top + y * view.scale);
      ctx.lineTo(view.left + width, view.top + y * view.scale);
    }
    ctx.strokeStyle = colors.grid;
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  drawTargetArea() {
    const { ctx, colors, screen, view } = this;
    const { target_mode: mode, region, screen_margin: margin, random_radius: radius } = this.config.movement;
    ctx.fillStyle = colors.indigoSoft;
    ctx.strokeStyle = colors.indigo;
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 4]);
    if (mode === "custom_region" || mode === "full_screen") {
      const inset = Math.min(margin, Math.min(screen.width, screen.height) / 4);
      const [x1, y1, x2, y2] = mode === "custom_region"
        ? [region.x1, region.y1, region.x2, region.y2]
        : [screen.x + inset, screen.y + inset, screen.x + screen.width - inset, screen.y + screen.height - inset];
      const [left, top] = this.toCanvas(x1, y1);
      const [right, bottom] = this.toCanvas(x2, y2);
      ctx.beginPath();
      ctx.rect(left, top, right - left, bottom - top);
      ctx.fill();
      ctx.stroke();
    } else if (radius > 0) {
      for (const point of this.points()) {
        ctx.beginPath();
        ctx.arc(...this.toCanvas(point.x, point.y), radius * view.scale, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    }
    ctx.setLineDash([]);
  }

  drawPath(now) {
    const path = this.telemetry?.active_path;
    if (!path || path.length < 2) return;
    const { ctx, colors } = this;
    const running = this.telemetry.running;
    ctx.beginPath();
    path.forEach(([x, y], i) => {
      const [cx, cy] = this.toCanvas(x, y);
      if (i) ctx.lineTo(cx, cy); else ctx.moveTo(cx, cy);
    });
    ctx.save();
    ctx.lineJoin = ctx.lineCap = "round";
    ctx.strokeStyle = colors.amber;
    ctx.globalAlpha = running ? 0.95 : 0.4;
    ctx.lineWidth = 2.2;
    if (running) {
      ctx.shadowColor = colors.amber;
      ctx.shadowBlur = 10;
    }
    ctx.stroke();
    ctx.restore();

    if (running && this.telemetry.last_target) {
      const [tx, ty] = this.toCanvas(...this.telemetry.last_target);
      const swell = this.reducedMotion.matches ? 0 : Math.sin(now / 180) * 1.2;
      ctx.beginPath();
      ctx.arc(tx, ty, 5 + swell, 0, Math.PI * 2);
      ctx.strokeStyle = colors.amber;
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }

  drawPins() {
    const { ctx, colors } = this;
    const active = this.telemetry?.running ? this.telemetry.active_point_index : -1;
    const right = this.view.left + this.screen.width * this.view.scale;
    ctx.textBaseline = "middle";
    this.points().forEach((point, index) => {
      const [cx, cy] = this.toCanvas(point.x, point.y);
      const emphasised = index === active || index === this.hoverIndex;
      if (emphasised) {
        ctx.beginPath();
        ctx.arc(cx, cy, ScreenMap.PIN_RADIUS + 5, 0, Math.PI * 2);
        ctx.fillStyle = colors.emeraldSoft;
        ctx.fill();
      }
      ctx.beginPath();
      ctx.arc(cx, cy, ScreenMap.PIN_RADIUS, 0, Math.PI * 2);
      ctx.fillStyle = colors.emerald;
      ctx.fill();
      ctx.strokeStyle = colors.surface;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.fillStyle = colors.onBright;
      ctx.font = `700 11px ${this.font}`;
      ctx.fillText(String(index + 1), cx, cy + 0.5);

      const label = point.label.length > 22 ? `${point.label.slice(0, 21)}…` : point.label;
      if (!label) return;
      ctx.font = `550 12px ${this.font}`;
      const flip = cx + 18 + ctx.measureText(label).width > right;
      ctx.textAlign = flip ? "right" : "left";
      const lx = flip ? cx - 16 : cx + 16;
      ctx.strokeStyle = colors.bg;
      ctx.lineWidth = 4;
      ctx.lineJoin = "round";
      ctx.strokeText(label, lx, cy);
      ctx.fillStyle = colors.text;
      ctx.fillText(label, lx, cy);
    });
  }

  drawRipples(now) {
    const { ctx, colors } = this;
    this.ripples = this.ripples.filter((r) => now - r.at < ScreenMap.RIPPLE_MS);
    for (const ripple of this.ripples) {
      const t = Math.max(0, (now - ripple.at) / ScreenMap.RIPPLE_MS);
      const eased = this.reducedMotion.matches ? 0.5 : 1 - (1 - t) ** 3;
      ctx.beginPath();
      ctx.arc(...this.toCanvas(...ripple.pos), 4 + eased * 24, 0, Math.PI * 2);
      ctx.globalAlpha = 1 - t;
      ctx.strokeStyle = colors.rose;
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    return this.ripples.length > 0;
  }

  drawCursor(elapsed) {
    const target = this.telemetry?.current_pos;
    if (!target) return false;
    if (!this.cursor || this.reducedMotion.matches) this.cursor = [...target];
    // Telemetry arrives at ~28 Hz; ease between samples for smooth 60 fps motion.
    const k = 1 - Math.exp(-elapsed / 28);
    this.cursor[0] += (target[0] - this.cursor[0]) * k;
    this.cursor[1] += (target[1] - this.cursor[1]) * k;
    const moving = Math.hypot(target[0] - this.cursor[0], target[1] - this.cursor[1]) > 0.5;

    const { ctx, colors } = this;
    const [cx, cy] = this.toCanvas(...this.cursor);
    ctx.save();
    ctx.translate(cx, cy);
    ctx.beginPath(); // arrow pointer with its tip at the exact position
    ctx.moveTo(0, 0);
    ctx.lineTo(0, 14);
    ctx.lineTo(3.8, 10.8);
    ctx.lineTo(9.8, 10.2);
    ctx.closePath();
    ctx.fillStyle = colors.text;
    ctx.strokeStyle = colors.bg;
    ctx.lineWidth = 2.5;
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.fill();
    ctx.restore();
    return moving;
  }
}
