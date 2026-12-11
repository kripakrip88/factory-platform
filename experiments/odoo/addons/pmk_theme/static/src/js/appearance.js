/** @odoo-module **/
/**
 * Персональное «Оформление» в меню аватарки (Антон, 11.12.2026):
 * выбор стиля акцентов (Жидкое стекло / Матовое стекло / Шёлковый / Плоский),
 * цветовой палитры (Лайм ПМК / Шалфей / Небо / Графит) и лёгкого стеклянного
 * блеска на рамках/меню. Хранится в localStorage браузера — каждый сотрудник
 * настраивает под себя, мгновенное переключение, 0 нагрузки на сервер.
 */
import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";

const KEY_SURFACE = "pmk_ui_surface";
const KEY_ACCENT = "pmk_ui_accent";
const KEY_FRAMES = "pmk_ui_glass_frames";

export const SURFACES = [
    { id: "liquid", name: "Жидкое стекло", desc: "Диагональный перелив и стеклянная кромка (iOS / macOS)" },
    { id: "frosted", name: "Матовое стекло", desc: "Полупрозрачный градиент и тонкий верхний блик" },
    { id: "satin", name: "Шёлковый объём", desc: "Мягкий объём и микротень без прозрачности" },
    { id: "flat", name: "Плоский", desc: "Классическая ровная заливка без бликов" },
];

export const ACCENTS = [
    { id: "lime", name: "Лайм ПМК", dot: "#b7d95c" },
    { id: "sage", name: "Шалфей", dot: "#7ec482" },
    { id: "sky", name: "Небо", dot: "#70aee8" },
    { id: "graphite", name: "Графит", dot: "#8a92a1" },
];

const SURFACE_IDS = SURFACES.map((s) => s.id);
const ACCENT_IDS = ACCENTS.map((a) => a.id);

export function loadAppearance() {
    let surface = "liquid";
    let accent = "lime";
    let glassFrames = true;
    try {
        const s = window.localStorage.getItem(KEY_SURFACE);
        if (SURFACE_IDS.includes(s)) surface = s;
        const a = window.localStorage.getItem(KEY_ACCENT);
        if (ACCENT_IDS.includes(a)) accent = a;
        const f = window.localStorage.getItem(KEY_FRAMES);
        if (f === "0" || f === "1") glassFrames = f === "1";
    } catch {
        // private mode / storage disabled
    }
    return { surface, accent, glassFrames };
}

export function applyAppearance({ surface, accent, glassFrames }) {
    const body = document.body;
    if (!body) return;
    for (const id of SURFACE_IDS) body.classList.remove(`pmk-surf-${id}`);
    for (const id of ACCENT_IDS) body.classList.remove(`pmk-acc-${id}`);
    body.classList.add(`pmk-surf-${surface}`, `pmk-acc-${accent}`);
    body.classList.toggle("pmk-glass-frames", Boolean(glassFrames));
}

export function saveAppearance(prefs) {
    try {
        window.localStorage.setItem(KEY_SURFACE, prefs.surface);
        window.localStorage.setItem(KEY_ACCENT, prefs.accent);
        window.localStorage.setItem(KEY_FRAMES, prefs.glassFrames ? "1" : "0");
    } catch {
        // ignore storage errors
    }
    applyAppearance(prefs);
}

// Применяем сразу при загрузке бандла (и повторно после DOMContentLoaded на случай раннего старта).
const initial = loadAppearance();
if (document.body) {
    applyAppearance(initial);
} else {
    document.addEventListener("DOMContentLoaded", () => applyAppearance(loadAppearance()), { once: true });
}

export class PmkAppearanceDialog extends Component {
    static template = "pmk_theme.AppearanceDialog";
    static components = { Dialog };
    static props = { close: Function };

    setup() {
        const cur = loadAppearance();
        this.surfaces = SURFACES;
        this.accents = ACCENTS;
        this.state = useState({
            surface: cur.surface,
            accent: cur.accent,
            glassFrames: cur.glassFrames,
        });
    }

    selectSurface(id) {
        this.state.surface = id;
        saveAppearance(this.state);
    }

    selectAccent(id) {
        this.state.accent = id;
        saveAppearance(this.state);
    }

    toggleGlassFrames(ev) {
        this.state.glassFrames = Boolean(ev.target.checked);
        saveAppearance(this.state);
    }

    resetDefaults() {
        this.state.surface = "liquid";
        this.state.accent = "lime";
        this.state.glassFrames = true;
        saveAppearance(this.state);
    }
}

registry.category("user_menuitems").add(
    "pmk_appearance",
    (env) => ({
        type: "item",
        id: "pmk_appearance",
        description: "Оформление",
        callback: () => {
            env.services.dialog.add(PmkAppearanceDialog, {});
        },
        sequence: 18,
    }),
    { force: true }
);
