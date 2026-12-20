/** @odoo-module **/
/**
 * Персональное «Оформление» в меню аватарки (Антон, 11.12.2026; апгрейд 17.12.2026):
 * - Расположение меню: Верхнее (по умолчанию) ↔ Боковое (фиксированная левая панель 224px / 58px)
 * - Размер шрифта: Компактный (92%) / Обычный (100%) / Крупный (110%) / Очень крупный (120%)
 * - Цвет заднего фона (светлая тема): Светлый лёд / Спокойный серый / Приглушённый сланец / Тёплый матовый
 * - Ч/Б гибрид: светлый фон + контрастные тёмные акцентные блоки (#181b20)
 * - Стиль акцентов (Жидкое / Матовое / Шёлковый / Плоский), палитра и лёгкое стекло на рамках.
 * Всё хранится в localStorage браузера — мгновенное переключение, 0 нагрузки на сервер.
 */
import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";

const KEY_SURFACE = "pmk_ui_surface";
const KEY_ACCENT = "pmk_ui_accent";
const KEY_FRAMES = "pmk_ui_glass_frames";
const KEY_NAV = "pmk_ui_nav";
const KEY_SIDE_COLLAPSED = "pmk_ui_side_collapsed";
const KEY_FONT_SIZE = "pmk_ui_font_size";
const KEY_BG = "pmk_ui_bg";
const KEY_MONO = "pmk_ui_mono_hybrid";

export const NAV_MODES = [
    { id: "top", name: "Верхнее", desc: "Классическая шапка в две строки" },
    { id: "side", name: "Боковое", desc: "Левая панель 224 px, больше места сверху" },
];

export const FONT_SIZES = [
    { id: "sm", name: "Компактный", pct: "92%" },
    { id: "md", name: "Обычный", pct: "100%" },
    { id: "lg", name: "Крупный", pct: "110%" },
    { id: "xl", name: "Очень крупный", pct: "120%" },
];

export const BG_PRESETS = [
    { id: "ice", name: "Светлый лёд", swatch: "#f4f6f8" },
    { id: "soft", name: "Спокойный серый", swatch: "#e9edf2" },
    { id: "slate", name: "Приглушённый сланец", swatch: "#dfe4ec" },
    { id: "warm", name: "Тёплый матовый", swatch: "#eceae4" },
];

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

const NAV_IDS = NAV_MODES.map((n) => n.id);
const FS_IDS = FONT_SIZES.map((f) => f.id);
const BG_IDS = BG_PRESETS.map((b) => b.id);
const SURFACE_IDS = SURFACES.map((s) => s.id);
const ACCENT_IDS = ACCENTS.map((a) => a.id);

export const DEFAULT_APPEARANCE = {
    surface: "liquid",
    accent: "lime",
    glassFrames: true,
    nav: "top",
    sideCollapsed: false,
    fontSize: "md",
    bg: "ice",
    monoHybrid: false,
};

export function loadAppearance() {
    const prefs = { ...DEFAULT_APPEARANCE };
    try {
        const s = window.localStorage.getItem(KEY_SURFACE);
        if (SURFACE_IDS.includes(s)) prefs.surface = s;
        const a = window.localStorage.getItem(KEY_ACCENT);
        if (ACCENT_IDS.includes(a)) prefs.accent = a;
        const f = window.localStorage.getItem(KEY_FRAMES);
        if (f === "0" || f === "1") prefs.glassFrames = f === "1";
        const n = window.localStorage.getItem(KEY_NAV);
        if (NAV_IDS.includes(n)) prefs.nav = n;
        const sc = window.localStorage.getItem(KEY_SIDE_COLLAPSED);
        if (sc === "0" || sc === "1") prefs.sideCollapsed = sc === "1";
        const fs = window.localStorage.getItem(KEY_FONT_SIZE);
        if (FS_IDS.includes(fs)) prefs.fontSize = fs;
        const bg = window.localStorage.getItem(KEY_BG);
        if (BG_IDS.includes(bg)) prefs.bg = bg;
        const mono = window.localStorage.getItem(KEY_MONO);
        if (mono === "0" || mono === "1") prefs.monoHybrid = mono === "1";
    } catch {
        // private mode / storage disabled
    }
    return prefs;
}

function updateSideToggleVisual(btn, collapsed) {
    if (!btn) return;
    btn.setAttribute("title", collapsed ? "Развернуть боковую панель" : "Свернуть боковую панель");
    btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    const arrow = btn.querySelector(".pmk-side-toggle__ico");
    if (arrow) arrow.textContent = collapsed ? "»" : "«";
}

function ensureSideToggleButton() {
    const header = document.querySelector("header.o_navbar");
    if (!header) return;
    // Удаляем, если старая версия успела вставить внутрь nav.o_main_navbar
    const stray = header.querySelector("nav.o_main_navbar > .pmk-side-toggle");
    if (stray) stray.remove();
    let btn = header.querySelector(":scope > .pmk-side-toggle");
    if (!btn) {
        btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pmk-side-toggle";
        btn.innerHTML = '<span class="pmk-side-toggle__brand">ПМК Парк</span><span class="pmk-side-toggle__ico" aria-hidden="true">«</span>';
        btn.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const cur = loadAppearance();
            cur.sideCollapsed = !cur.sideCollapsed;
            saveAppearance(cur);
        });
        header.insertBefore(btn, header.firstChild);
    }
    updateSideToggleVisual(btn, document.body.classList.contains("pmk-nav-side-collapsed"));
}

let sideObserverStarted = false;
function startSideObserver() {
    if (sideObserverStarted || !document.body) return;
    sideObserverStarted = true;
    const obs = new MutationObserver(() => {
        if (document.body.classList.contains("pmk-nav-side")) {
            ensureSideToggleButton();
        }
    });
    obs.observe(document.body, { childList: true, subtree: false });
}

export function applyAppearance(prefs) {
    const body = document.body;
    const html = document.documentElement;
    if (!body) return;

    for (const id of SURFACE_IDS) body.classList.remove(`pmk-surf-${id}`);
    for (const id of ACCENT_IDS) body.classList.remove(`pmk-acc-${id}`);
    for (const id of FS_IDS) {
        body.classList.remove(`pmk-fs-${id}`);
        if (html) html.classList.remove(`pmk-fs-${id}`);
    }
    for (const id of BG_IDS) body.classList.remove(`pmk-bg-${id}`);

    body.classList.add(
        `pmk-surf-${prefs.surface}`,
        `pmk-acc-${prefs.accent}`,
        `pmk-fs-${prefs.fontSize}`,
        `pmk-bg-${prefs.bg}`
    );
    if (html) html.classList.add(`pmk-fs-${prefs.fontSize}`);

    body.classList.toggle("pmk-glass-frames", Boolean(prefs.glassFrames));
    body.classList.toggle("pmk-nav-side", prefs.nav === "side");
    const wasCompact = body.classList.contains("pmk-nav-side-collapsed");
    const compact = body.classList.toggle("pmk-nav-side-collapsed", prefs.nav === "side" && Boolean(prefs.sideCollapsed));
    if (wasCompact !== compact) {
        window.dispatchEvent(new CustomEvent("pmk:side-layout-changed", { detail: compact }));
    }
    body.classList.toggle("pmk-mono-hybrid", Boolean(prefs.monoHybrid));

    if (prefs.nav === "side") {
        ensureSideToggleButton();
        ensureSideToggleButton();
    startSideObserver();
    }
}

export function saveAppearance(prefs) {
    try {
        window.localStorage.setItem(KEY_SURFACE, prefs.surface);
        window.localStorage.setItem(KEY_ACCENT, prefs.accent);
        window.localStorage.setItem(KEY_FRAMES, prefs.glassFrames ? "1" : "0");
        window.localStorage.setItem(KEY_NAV, prefs.nav);
        window.localStorage.setItem(KEY_SIDE_COLLAPSED, prefs.sideCollapsed ? "1" : "0");
        window.localStorage.setItem(KEY_FONT_SIZE, prefs.fontSize);
        window.localStorage.setItem(KEY_BG, prefs.bg);
        window.localStorage.setItem(KEY_MONO, prefs.monoHybrid ? "1" : "0");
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
        this.navModes = NAV_MODES;
        this.fontSizes = FONT_SIZES;
        this.bgPresets = BG_PRESETS;
        this.surfaces = SURFACES;
        this.accents = ACCENTS;
        this.state = useState({ ...cur });
    }

    selectNav(id) {
        this.state.nav = id;
        if (id !== "side") this.state.sideCollapsed = false;
        saveAppearance(this.state);
    }

    selectFontSize(id) {
        this.state.fontSize = id;
        saveAppearance(this.state);
    }

    selectBg(id) {
        this.state.bg = id;
        saveAppearance(this.state);
    }

    toggleMonoHybrid(ev) {
        this.state.monoHybrid = Boolean(ev.target.checked);
        saveAppearance(this.state);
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
        Object.assign(this.state, DEFAULT_APPEARANCE);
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
