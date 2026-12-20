/** @odoo-module **/
// Строка разделов + древовидное боковое меню с подпапками и сворачиванием.

import { useState } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { NavBar } from "@web/webclient/navbar/navbar";

const FIRST_APPS = [
    "pmk_mail_next.menu_pmk_mail_root",
    "pmk_theme.menu_pmk_sales",
    "pmk_calc.menu_pmk_calc",
    "pmk_theme.menu_pmk_purchase",
    "pmk_laser.menu_pmk_laser",
];
const HIDDEN_APPS = ["base.menu_administration"];
const OPEN_APPS_KEY = "pmk_side_open_apps_v1";
const OPEN_SECS_KEY = "pmk_side_open_secs_v1";

function loadSet(key) {
    try {
        const raw = window.localStorage.getItem(key);
        const arr = raw ? JSON.parse(raw) : null;
        return Array.isArray(arr) ? new Set(arr) : null;
    } catch {
        return null;
    }
}

function saveSet(key, set) {
    try {
        window.localStorage.setItem(key, JSON.stringify([...set]));
    } catch {
        // ignore
    }
}

export function orderApps(apps) {
    const visible = apps.filter((app) => !HIDDEN_APPS.includes(app.xmlid));
    const first = FIRST_APPS.map((xmlid) => visible.find((app) => app.xmlid === xmlid)).filter(Boolean);
    const middle = visible.filter((app) => !FIRST_APPS.includes(app.xmlid));
    return [...first, ...middle];
}

patch(NavBar.prototype, {
    setup() {
        super.setup(...arguments);
        const savedApps = loadSet(OPEN_APPS_KEY);
        const savedSecs = loadSet(OPEN_SECS_KEY);
        const cur = this.menuService.getCurrentApp();
        if (savedApps) {
            if (cur) savedApps.add(cur.id);
        }
        this.pmkSideState = useState({
            openApps: savedApps ? [...savedApps] : (cur ? [cur.id] : []),
            openSecs: savedSecs ? [...savedSecs] : [],
        });
    },

    async adapt() {
        if (document.body?.classList.contains("pmk-nav-side") && window.innerWidth >= 1024) {
            this.currentAppSectionsExtra = [];
            return;
        }
        return super.adapt(...arguments);
    },

    get pmkMainApps() {
        return orderApps(this.menuService.getApps());
    },

    get pmkMoreApps() {
        return [];
    },

    get pmkActiveMoreApp() {
        return null;
    },

    pmkIsSideOpenApp(appId) {
        if (!this.pmkSideState) return false;
        const cur = this.menuService.getCurrentApp();
        if (cur && cur.id === appId && !this.pmkSideState.openApps.includes(appId)) {
            this.pmkSideState.openApps.push(appId);
        }
        return this.pmkSideState.openApps.includes(appId);
    },

    pmkToggleSideApp(appId) {
        if (!this.pmkSideState) return;
        const s = new Set(this.pmkSideState.openApps);
        if (s.has(appId)) {
            s.delete(appId);
        } else {
            s.add(appId);
        }
        this.pmkSideState.openApps = [...s];
        saveSet(OPEN_APPS_KEY, s);
    },

    pmkSelectSideApp(app) {
        if (this.pmkSideState) {
            const s = new Set(this.pmkSideState.openApps);
            s.add(app.id);
            this.pmkSideState.openApps = [...s];
            saveSet(OPEN_APPS_KEY, s);
        }
        return this.onNavBarDropdownItemSelection(app);
    },

    pmkSideSections(app) {
        return this.pmkAppSections(app).filter((s) => {
            const nm = String(s.name || "").trim().toLowerCase();
            return nm !== "главная";
        });
    },

    pmkSideIcon(item, isApp = false) {
        const xmlid = String(item?.xmlid || "").toLowerCase();
        const nm = String(item?.name || "").trim().toLowerCase();
        if (isApp) {
            if (xmlid.includes("mail") || nm.includes("почт")) return ["fa-envelope", "#3b82f6"];
            if (xmlid.includes("sales") || nm.includes("продаж")) return ["fa-line-chart", "#16a34a"];
            if (xmlid.includes("purchase") || nm.includes("закуп")) return ["fa-shopping-cart", "#059669"];
            if (xmlid.includes("calc") || xmlid.includes("laser") || xmlid.includes("prod") || nm.includes("производ")) return ["fa-cogs", "#d97706"];
            if (xmlid.includes("finance") || xmlid.includes("bank") || nm.includes("финанс")) return ["fa-money", "#10b981"];
            if (xmlid.includes("ref") || xmlid.includes("partner") || nm.includes("справоч")) return ["fa-book", "#db2777"];
            if (xmlid.includes("project") || nm.includes("проект")) return ["fa-tasks", "#ca8a04"];
            return ["fa-th-large", "#667085"];
        }
        if (nm.includes("воронк")) return ["fa-filter", "#6366f1"];
        if (nm.includes("счета покуп") || nm.includes("счет")) return ["fa-file-text-o", "#3b82f6"];
        if (nm.includes("расчёт") || nm.includes("расчет")) return ["fa-calculator", "#f59e0b"];
        if (nm.includes("заказы в работе")) return ["fa-wrench", "#0ea5e9"];
        if (nm.includes("тендер")) return ["fa-gavel", "#8b5cf6"];
        if (nm.includes("лид")) return ["fa-bullseye", "#ec4899"];
        if (nm.includes("чат")) return ["fa-comments-o", "#10b981"];
        if (nm.includes("заявки на металл") || nm.includes("снабжен")) return ["fa-cubes", "#059669"];
        if (nm.includes("заказы постав")) return ["fa-truck", "#0284c7"];
        if (nm.includes("счета постав")) return ["fa-files-o", "#64748b"];
        if (nm.includes("цены постав") || nm.includes("прайс")) return ["fa-tags", "#d97706"];
        if (nm.includes("поступлен") || nm.includes("банк")) return ["fa-university", "#10b981"];
        if (nm.includes("дебитор") || nm.includes("постоплат")) return ["fa-clock-o", "#f59e0b"];
        if (nm.includes("банковск")) return ["fa-credit-card", "#0ea5e9"];
        if (nm.includes("контрагент") || nm.includes("поставщик")) return ["fa-address-book-o", "#6366f1"];
        if (nm.includes("договор")) return ["fa-handshake-o", "#059669"];
        if (nm.includes("номенклатур")) return ["fa-th-list", "#3b82f6"];
        if (nm.includes("сертификат")) return ["fa-certificate", "#eab308"];
        if (nm.includes("шаблон")) return ["fa-sliders", "#8b5cf6"];
        if (nm.includes("сотрудник")) return ["fa-users", "#db2777"];
        if (nm.includes("задач")) return ["fa-check-square-o", "#16a34a"];
        return ["fa-angle-right", "#98a2b3"];
    },

    pmkAppSections(app) {
        if (!app || !this.menuService) return [];
        const tree = this.menuService.getMenuAsTree(app.id);
        return (tree && tree.childrenTree) || [];
    },

    pmkIsSideOpenSec(secId) {
        return Boolean(this.pmkSideState && this.pmkSideState.openSecs.includes(secId));
    },

    pmkToggleSideSec(secId) {
        if (!this.pmkSideState) return;
        const s = new Set(this.pmkSideState.openSecs);
        if (s.has(secId)) {
            s.delete(secId);
        } else {
            s.add(secId);
        }
        this.pmkSideState.openSecs = [...s];
        saveSet(OPEN_SECS_KEY, s);
    },

    pmkIsSecActive(sec) {
        const href = this.getMenuItemHref(sec);
        if (!href) return false;
        const path = window.location.pathname;
        return href === path || (href.length > 6 && path.startsWith(href + "/"));
    },
});
