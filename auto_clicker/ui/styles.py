"""Modern GTK4 / Libadwaita stylesheet for Auto-Clicker."""

APP_CSS = """
/* === Global Layout & Cards === */
.section-card {
    background-color: alpha(@card_bg_color, 0.96);
    border: 1px solid alpha(@window_fg_color, 0.10);
    border-radius: 14px;
    padding: 14px 16px;
}

.hero-card {
    background: linear-gradient(
        135deg,
        alpha(#2563eb, 0.14),
        alpha(#10b981, 0.08)
    );
    border: 1px solid alpha(#3b82f6, 0.28);
    border-radius: 16px;
    padding: 16px 18px;
}

.section-header {
    font-weight: 700;
    font-size: 13.5px;
    letter-spacing: 0.2px;
}

.section-badge {
    background-color: alpha(#3b82f6, 0.18);
    color: #3b82f6;
    font-weight: 800;
    font-size: 11px;
    border-radius: 999px;
    padding: 2px 8px;
    min-width: 22px;
}

.dim-caption {
    opacity: 0.72;
    font-size: 12px;
}

.field-label {
    font-size: 12.5px;
    font-weight: 600;
    opacity: 0.88;
}

/* === Telemetry KPI Boxes === */
.kpi-box {
    background-color: alpha(@window_bg_color, 0.55);
    border: 1px solid alpha(@window_fg_color, 0.08);
    border-radius: 12px;
    padding: 10px 12px;
}

.kpi-title {
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.8px;
    opacity: 0.65;
}

.kpi-value {
    font-family: "JetBrains Mono", "Fira Code", "Ubuntu Mono", monospace;
    font-size: 22px;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
}

.kpi-value-accent {
    color: #3b82f6;
}

.kpi-value-green {
    color: #10b981;
}

.kpi-value-amber {
    color: #f59e0b;
}

/* === Header Status Pill === */
.status-pill {
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 700;
    border: 1px solid alpha(@window_fg_color, 0.12);
    background-color: alpha(@window_fg_color, 0.06);
}

.status-pill.running {
    background-color: alpha(#10b981, 0.18);
    border-color: alpha(#10b981, 0.45);
    color: #10b981;
}

.status-pill.paused {
    background-color: alpha(#f59e0b, 0.18);
    border-color: alpha(#f59e0b, 0.45);
    color: #f59e0b;
}

.status-pill.sim {
    background-color: alpha(#8b5cf6, 0.18);
    border-color: alpha(#8b5cf6, 0.45);
    color: #8b5cf6;
}

/* === Action Buttons === */
button.start-btn {
    background-image: none;
    background-color: #10b981;
    color: #ffffff;
    font-weight: 700;
    font-size: 14px;
    border-radius: 10px;
    padding: 10px 18px;
}

button.start-btn:hover {
    background-color: #059669;
}

button.stop-btn {
    background-image: none;
    background-color: #ef4444;
    color: #ffffff;
    font-weight: 700;
    font-size: 14px;
    border-radius: 10px;
    padding: 10px 18px;
}

button.stop-btn:hover {
    background-color: #dc2626;
}

button.pause-btn {
    font-weight: 600;
    font-size: 13px;
    border-radius: 10px;
    padding: 10px 14px;
}

button.preset-pill {
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
    min-height: 24px;
}

/* === Saved Point List === */
.points-list {
    background-color: transparent;
    border-radius: 10px;
}

.points-list > row {
    border-radius: 9px;
    margin-bottom: 4px;
    padding: 6px 8px;
    background-color: alpha(@window_fg_color, 0.04);
    border: 1px solid alpha(@window_fg_color, 0.06);
}

.points-list > row.active-point-row {
    background-color: alpha(#10b981, 0.14);
    border-color: alpha(#10b981, 0.45);
}

.coord-chip {
    font-family: "JetBrains Mono", "Fira Code", "Ubuntu Mono", monospace;
    font-size: 12px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 6px;
    background-color: alpha(#3b82f6, 0.14);
    color: #3b82f6;
}

/* === Canvas Frame === */
.canvas-frame {
    border-radius: 12px;
    border: 1px solid alpha(@window_fg_color, 0.12);
    background-color: #0f172a;
}

/* === Progress Bar === */
progressbar.hero-progress trough {
    min-height: 8px;
    border-radius: 999px;
    background-color: alpha(@window_fg_color, 0.10);
}

progressbar.hero-progress progress {
    min-height: 8px;
    border-radius: 999px;
    background-color: #3b82f6;
}

/* === Activity Log === */
textview.activity-log {
    font-family: "JetBrains Mono", "Fira Code", "Ubuntu Mono", monospace;
    font-size: 11.5px;
    background-color: alpha(@window_bg_color, 0.45);
    padding: 8px;
}

textview.activity-log text {
    background-color: transparent;
}

/* === Footer Status Bar === */
.footer-bar {
    padding: 6px 14px;
    border-top: 1px solid alpha(@window_fg_color, 0.08);
    background-color: alpha(@headerbar_bg_color, 0.70);
    font-size: 11.5px;
}

/* === Translucent Wayland Picker Overlay === */
window.picker-overlay,
window.picker-overlay.background {
    background-color: rgba(15, 23, 42, 0.24);
    background-image: none;
}

window.picker-overlay-stealth,
window.picker-overlay-stealth.background {
    background-color: rgba(0, 0, 0, 0.01);
    background-image: none;
}
"""
