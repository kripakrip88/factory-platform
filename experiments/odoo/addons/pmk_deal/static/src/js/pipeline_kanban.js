/** @odoo-module **/
// Воронка сделок (crm.lead): редизайн канбана (гибрид Attio + Bonsai + ClickUp + Plain).
//   • Широкие колонки 310 px с независимой прокруткой, плотным sticky-заголовком (без зазоров)
//     и персональным сворачиванием в вертикальную полоску 38 px (localStorage);
//   • Просторная белая карточка со строками «иконка + значение» (компания, контакт, телефон tel:,
//     сумма, задача/дедлайн, счета, теги, дни в этапе, менеджер);
//   • Кнопка «Настроить вид»: видимость полей, 24 FA-иконки, 7 цветов подсветки строк,
//     правила цветной 3px-полоски слева и управление этапами (всё в localStorage под менеджера);
//   • Адаптивная панель быстрых фильтров со счётчиками + «+ Свой фильтр» (сохраняется в localStorage):
//     слева (210 px, скруглённая карточка) на >= 1400 px и поповер «Фильтры» на < 1400 px.
//
// ⚠️ ТОЛЬКО ВОРОНКА: всё включается признаком env.pmkPipeline (класс o_opportunity_kanban).
// Канбан лидов и прогнозный канбан остаются штатными.

import {
    Component,
    onMounted,
    onPatched,
    onWillStart,
    onWillUnmount,
    toRaw,
    useRef,
    useState,
    useSubEnv,
} from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { user } from "@web/core/user";
import { AnimatedNumber } from "@web/views/view_components/animated_number";
import { CrmColumnProgress } from "@crm/views/crm_kanban/crm_column_progress";
import { CrmKanbanRenderer } from "@crm/views/crm_kanban/crm_kanban_renderer";
import { rubShort } from "./money_short";

/** Вид — воронка сделок, а не другой канбан с js_class="crm_kanban". */
export function isPipelineArch(archInfo) {
    const cls = (archInfo?.className || "").split(/\s+/);
    return cls.includes("o_opportunity_kanban") && !cls.includes("o_crm_forecast_kanban");
}

export const PMK_CARD_FIELDS = [
    { key: "company", label: "Компания", defaultIcon: "fa-building-o" },
    { key: "contact", label: "Имя контакта", defaultIcon: "fa-user-o" },
    { key: "phone", label: "Телефон", defaultIcon: "fa-phone" },
    { key: "amount", label: "Сумма", defaultIcon: "fa-rub" },
    { key: "deadline", label: "Задача / дедлайн", defaultIcon: "fa-calendar-o" },
    { key: "invoice", label: "Счёт / КП", defaultIcon: "fa-file-text-o" },
    { key: "tags", label: "Теги", defaultIcon: "fa-tag" },
    { key: "days", label: "Дни в этапе", defaultIcon: "fa-clock-o" },
    { key: "manager", label: "Менеджер", defaultIcon: "fa-user-circle-o" },
];

export const PMK_ICON_CHOICES = [
    "fa-building-o",
    "fa-user-o",
    "fa-phone",
    "fa-rub",
    "fa-calendar-o",
    "fa-clock-o",
    "fa-tag",
    "fa-briefcase",
    "fa-file-text-o",
    "fa-user-circle-o",
    "fa-star-o",
    "fa-bolt",
    "fa-envelope-o",
    "fa-map-marker",
    "fa-flag-o",
    "fa-check-circle-o",
    "fa-industry",
    "fa-truck",
    "fa-cube",
    "fa-comment-o",
    "fa-bell-o",
    "fa-money",
    "fa-bookmark-o",
    "fa-paperclip",
];

export const PMK_ROW_COLORS = [
    { key: "neutral", label: "Серый", hex: "#667085" },
    { key: "blue", label: "Синий", hex: "#2563eb" },
    { key: "green", label: "Зелёный", hex: "#059669" },
    { key: "amber", label: "Янтарный", hex: "#d97706" },
    { key: "red", label: "Красный", hex: "#dc2626" },
    { key: "purple", label: "Фиолетовый", hex: "#7c3aed" },
    { key: "cyan", label: "Бирюзовый", hex: "#0891b2" },
];

const ROW_TONE_CLASSES = PMK_ROW_COLORS.map((c) => `pmk-row-tone-${c.key}`);

function defaultPrefs() {
    const fields = {};
    const icons = {};
    const fieldColors = {};
    for (const f of PMK_CARD_FIELDS) {
        fields[f.key] = true;
        icons[f.key] = f.defaultIcon;
        fieldColors[f.key] = "neutral";
    }
    return {
        fields,
        icons,
        fieldColors,
        highlights: {
            overdue: true,
            stale: true,
            staleDays: 5,
            highValue: true,
            highValueAmount: 500000,
        },
        foldedCols: {},
        sidebarCollapsed: false,
        customFilters: [],
    };
}

function prefsStorageKey() {
    const uid = user?.userId || "anon";
    return `pmk_pipeline_prefs_v1_u${uid}`;
}

function loadPrefs() {
    const base = defaultPrefs();
    try {
        const raw = window.localStorage.getItem(prefsStorageKey());
        if (!raw) {
            return base;
        }
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
            if (parsed.fields && typeof parsed.fields === "object") {
                Object.assign(base.fields, parsed.fields);
            }
            if (parsed.icons && typeof parsed.icons === "object") {
                Object.assign(base.icons, parsed.icons);
            }
            if (parsed.fieldColors && typeof parsed.fieldColors === "object") {
                Object.assign(base.fieldColors, parsed.fieldColors);
            }
            if (parsed.highlights && typeof parsed.highlights === "object") {
                Object.assign(base.highlights, parsed.highlights);
                base.highlights.staleDays = Math.max(1, Number(base.highlights.staleDays) || 5);
                base.highlights.highValueAmount = Math.max(
                    0,
                    Number(base.highlights.highValueAmount) || 500000
                );
            }
            if (parsed.foldedCols && typeof parsed.foldedCols === "object") {
                base.foldedCols = { ...parsed.foldedCols };
            }
            if (typeof parsed.sidebarCollapsed === "boolean") {
                base.sidebarCollapsed = parsed.sidebarCollapsed;
            }
            if (Array.isArray(parsed.customFilters)) {
                base.customFilters = parsed.customFilters.filter(
                    (cf) => cf && typeof cf === "object" && cf.id && cf.name
                );
            }
        }
    } catch {
        // Ignore corrupted localStorage
    }
    return base;
}

function savePrefs(prefs) {
    try {
        window.localStorage.setItem(prefsStorageKey(), JSON.stringify(prefs));
    } catch {
        // Ignore quota errors
    }
}

function computeStaleDays(bodyEl) {
    const rottingDays = Number(bodyEl.dataset.pmkRottingDays || 0);
    if (rottingDays > 0) {
        return rottingDays;
    }
    const stageDate = bodyEl.dataset.pmkStageDate;
    if (!stageDate) {
        return 0;
    }
    const ts = Date.parse(stageDate.replace(" ", "T"));
    if (Number.isNaN(ts)) {
        return 0;
    }
    return Math.max(0, Math.floor((Date.now() - ts) / 86400000));
}

function readCardMeta(recordEl) {
    const body = recordEl.querySelector(".pmk-kc-card-body");
    if (!body) {
        return null;
    }
    const titleText = (recordEl.querySelector(".pmk-kc-title")?.textContent || "").toLowerCase();
    const companyText = (recordEl.querySelector(".pmk-kc-company")?.textContent || "").toLowerCase();
    const contactText = (recordEl.querySelector(".pmk-kc-contact")?.textContent || "").toLowerCase();
    return {
        overdue: body.dataset.pmkOverdue === "1",
        hasActivity: body.dataset.pmkHasActivity === "1",
        rotting: body.dataset.pmkRotting === "1",
        staleDays: computeStaleDays(body),
        hasPhone: body.dataset.pmkHasPhone === "1",
        hasPrice: body.dataset.pmkHasPrice === "1",
        revenue: Number(body.dataset.pmkRevenue || 0),
        priority: Number(body.dataset.pmkPriority || 0),
        userId: Number(body.dataset.pmkUserId || 0),
        userName: (body.dataset.pmkUserName || "").trim(),
        closed: body.dataset.pmkClosed === "1",
        searchText: `${titleText} ${companyText} ${contactText}`,
    };
}

function matchesCustomFilter(meta, cf) {
    if (!cf) {
        return true;
    }
    if (cf.text) {
        const q = String(cf.text).trim().toLowerCase();
        if (q && !meta.searchText.includes(q)) {
            return false;
        }
    }
    if (cf.managerId && Number(cf.managerId) > 0 && meta.userId !== Number(cf.managerId)) {
        return false;
    }
    if (cf.minAmount && Number(cf.minAmount) > 0 && meta.revenue < Number(cf.minAmount)) {
        return false;
    }
    if (cf.minDays && Number(cf.minDays) > 0 && meta.staleDays < Number(cf.minDays)) {
        return false;
    }
    if (cf.onlyPhone && !meta.hasPhone) {
        return false;
    }
    if (cf.onlyOverdue && !meta.overdue) {
        return false;
    }
    return true;
}

/** Сумма колонки воронки — «9,5 млн ₽» вместо «9 500к руб». Вне воронки — штатно. */
export class PmkColumnSum extends AnimatedNumber {
    format(value) {
        return this.env.pmkPipeline ? rubShort(value) : super.format(value);
    }
}

export class PmkColumnProgress extends CrmColumnProgress {
    static template = "pmk_deal.ColumnProgress";
    static components = { ...CrmColumnProgress.components, AnimatedNumber: PmkColumnSum };
}

// Шапка колонки ядра CRM не экспортирована — берём её у рендерера.
const CrmKanbanHeader = CrmKanbanRenderer.components.KanbanHeader;

const stageColorsByModel = new WeakMap();

async function loadStageColors(orm, model) {
    const key = toRaw(model);
    if (!stageColorsByModel.has(key)) {
        const promise = orm
            .searchRead("crm.stage", [], ["color"])
            .then((stages) => Object.fromEntries(stages.map((s) => [s.id, s.color || 0])))
            .catch(() => ({}));
        stageColorsByModel.set(key, promise);
    }
    return stageColorsByModel.get(key);
}

export class PmkKanbanHeader extends CrmKanbanHeader {
    static template = "pmk_deal.KanbanHeader";
    static components = { ...CrmKanbanHeader.components, ColumnProgress: PmkColumnProgress };

    setup() {
        super.setup();
        this.pmkStageColors = {};
        this.pmkState = this.env.pmkPipelineCtrl ? useState(this.env.pmkPipelineCtrl.state) : null;
        onWillStart(async () => {
            if (this.env.pmkPipeline && this.pmkGroupedByStage) {
                this.pmkStageColors = await loadStageColors(
                    this.env.services.orm,
                    this.props.list.model
                );
            }
        });
    }

    /** Колонки — этапы сделок (а не менеджеры, месяцы, теги…). */
    get pmkGroupedByStage() {
        return this.group.groupByField?.relation === "crm.stage";
    }

    /** Номер цвета этапа в палитре Odoo; 0 — без цвета, полосы нет. */
    get pmkStageColor() {
        if (!this.env.pmkPipeline || !this.pmkGroupedByStage || !this.group.value) {
            return 0;
        }
        return this.pmkStageColors[this.group.value] || 0;
    }

    /** Где этап в воронке, %: номер колонки среди развёрнутых / их число. */
    get pmkStageProgress() {
        const groups = (this.props.list.groups || []).filter((group) => !group.isFolded);
        const index = groups.findIndex((group) => group.id === this.group.id);
        return index < 0 || !groups.length ? 0 : Math.round(((index + 1) / groups.length) * 100);
    }

    get pmkColKey() {
        return String(this.group.value ?? this.group.id);
    }

    get isPmkLocalFolded() {
        if (!this.env.pmkPipeline || !this.pmkState) {
            return false;
        }
        return Boolean(this.pmkState.prefs.foldedCols?.[this.pmkColKey]);
    }

    onToggleLocalFold(ev) {
        ev.stopPropagation();
        ev.preventDefault();
        this.env.pmkPipelineCtrl?.toggleFoldColumn(this.pmkColKey);
    }
}

/** Список быстрых фильтров, своих фильтров и менеджеров (в сайдбаре и поповере < 1400px). */
export class PmkPipelineFilterList extends Component {
    static template = "pmk_deal.PipelineFilterList";
    static props = {
        ctrl: Object,
        onSelect: { type: Function, optional: true },
    };

    setup() {
        this.state = useState(this.props.ctrl.state);
        this.toolbarRef = useRef("toolbarRoot");
        this.form = useState({
            open: false,
            name: "",
            color: "blue",
            text: "",
            managerId: "",
            minAmount: "",
            minDays: "",
            onlyPhone: false,
            onlyOverdue: false,
        });
    }

    get colorChoices() {
        return PMK_ROW_COLORS;
    }

    get filters() {
        const staleDays = this.state.prefs.highlights.staleDays || 5;
        const c = this.state.counts;
        return [
            { key: "all", label: "Все сделки", icon: "fa-th-large", count: c.all || 0 },
            { key: "mine", label: "Мои сделки", icon: "fa-user-o", count: c.mine || 0 },
            {
                key: "overdue",
                label: "Просроченные",
                icon: "fa-exclamation-circle",
                tone: "danger",
                count: c.overdue || 0,
            },
            { key: "no_task", label: "Без задач", icon: "fa-calendar-times-o", count: c.no_task || 0 },
            {
                key: "stale",
                label: `Зависшие (> ${staleDays} дн.)`,
                icon: "fa-hourglass-half",
                tone: "warn",
                count: c.stale || 0,
            },
            { key: "has_phone", label: "С телефоном", icon: "fa-phone", count: c.has_phone || 0 },
            { key: "has_amount", label: "С суммой", icon: "fa-rub", count: c.has_amount || 0 },
        ];
    }

    colorHex(key) {
        return (PMK_ROW_COLORS.find((c) => c.key === key) || PMK_ROW_COLORS[1]).hex;
    }

    selectFilter(key) {
        this.props.ctrl.setQuickFilter(key);
        if (this.props.onSelect) {
            this.props.onSelect();
        }
    }

    selectCustomFilter(id) {
        this.props.ctrl.setQuickFilter(`custom:${id}`);
        if (this.props.onSelect) {
            this.props.onSelect();
        }
    }

    removeCustomFilter(ev, id) {
        ev.stopPropagation();
        ev.preventDefault();
        this.props.ctrl.removeCustomFilter(id);
    }

    selectManager(uid) {
        this.props.ctrl.toggleManagerFilter(uid);
        if (this.props.onSelect) {
            this.props.onSelect();
        }
    }

    toggleCreateForm() {
        this.form.open = !this.form.open;
        if (this.form.open) {
            this.form.name = "";
            this.form.color = "blue";
            this.form.text = "";
            this.form.managerId = "";
            this.form.minAmount = "";
            this.form.minDays = "";
            this.form.onlyPhone = false;
            this.form.onlyOverdue = false;
        }
    }

    saveCustomFilter() {
        const name = (this.form.name || "").trim();
        if (!name) {
            return;
        }
        const cf = {
            id: `f_${Date.now()}`,
            name,
            color: this.form.color || "blue",
            text: (this.form.text || "").trim(),
            managerId: this.form.managerId ? Number(this.form.managerId) : 0,
            minAmount: this.form.minAmount ? Math.max(0, Number(this.form.minAmount)) : 0,
            minDays: this.form.minDays ? Math.max(0, Number(this.form.minDays)) : 0,
            onlyPhone: Boolean(this.form.onlyPhone),
            onlyOverdue: Boolean(this.form.onlyOverdue),
        };
        this.props.ctrl.addCustomFilter(cf);
        this.form.open = false;
    }
}

/** Левая сворачиваемая панель быстрых фильтров (видна на >= 1400px). */
export class PmkPipelineSidebar extends Component {
    static template = "pmk_deal.PipelineSidebar";
    static components = { PmkPipelineFilterList };
    static props = {
        ctrl: Object,
    };

    setup() {
        this.state = useState(this.props.ctrl.state);
    }
}

/** Верхняя компактная панель воронки: кнопка «Фильтры» (< 1400px), активный фильтр и «Настроить вид». */
export class PmkPipelineToolbar extends Component {
    static template = "pmk_deal.PipelineToolbar";
    static components = { PmkPipelineFilterList };
    static props = {
        ctrl: Object,
    };

    setup() {
        this.state = useState(this.props.ctrl.state);
        this.ui = useState({
            openIconField: null,
            openColorField: null,
        });
        this._onDocClick = (ev) => {
            if (!ev.target.closest(".pmk-pipe-popover-anchor")) {
                this.props.ctrl.closePopovers();
                this.ui.openIconField = null;
                this.ui.openColorField = null;
            }
        };
        this._onKeyDown = (ev) => {
            if (ev.key === "Escape") {
                this.props.ctrl.closePopovers();
                this.ui.openIconField = null;
                this.ui.openColorField = null;
            }
        };
        const moveToolbar = () => {
            const el = this.toolbarRef?.el;
            const nav = el?.closest(".o_kanban_view")?.querySelector(".o_control_panel_navigation");
            if (el && nav && el.parentElement !== nav) {
                nav.prepend(el);
            }
        };
        onPatched(moveToolbar);
        onMounted(() => {
            moveToolbar();
            requestAnimationFrame(moveToolbar);
            setTimeout(moveToolbar, 150);
            setTimeout(moveToolbar, 500);
            document.addEventListener("click", this._onDocClick, true);
            document.addEventListener("keydown", this._onKeyDown);
        });
        onWillUnmount(() => {
            document.removeEventListener("click", this._onDocClick, true);
            document.removeEventListener("keydown", this._onKeyDown);
        });
    }

    get cardFields() {
        return PMK_CARD_FIELDS;
    }

    get iconChoices() {
        return PMK_ICON_CHOICES;
    }

    get colorChoices() {
        return PMK_ROW_COLORS;
    }

    colorHex(key) {
        return (PMK_ROW_COLORS.find((c) => c.key === key) || PMK_ROW_COLORS[0]).hex;
    }

    toggleIconPicker(fieldKey) {
        this.ui.openColorField = null;
        this.ui.openIconField = this.ui.openIconField === fieldKey ? null : fieldKey;
    }

    toggleColorPicker(fieldKey) {
        this.ui.openIconField = null;
        this.ui.openColorField = this.ui.openColorField === fieldKey ? null : fieldKey;
    }

    pickIcon(fieldKey, icon) {
        this.props.ctrl.setFieldIcon(fieldKey, icon);
        this.ui.openIconField = null;
    }

    pickColor(fieldKey, colorKey) {
        this.props.ctrl.setFieldColor(fieldKey, colorKey);
        this.ui.openColorField = null;
    }

    get activeFilterLabel() {
        const st = this.state;
        const parts = [];
        const map = {
            mine: "Мои сделки",
            overdue: "Просроченные",
            no_task: "Без задач",
            stale: `Зависшие (> ${st.prefs.highlights.staleDays} дн.)`,
            has_phone: "С телефоном",
            has_amount: "С суммой",
        };
        if (st.activeFilter && st.activeFilter !== "all") {
            if (st.activeFilter.startsWith("custom:")) {
                const cid = st.activeFilter.slice(7);
                const cf = (st.prefs.customFilters || []).find((f) => f.id === cid);
                if (cf) {
                    parts.push(cf.name);
                }
            } else if (map[st.activeFilter]) {
                parts.push(map[st.activeFilter]);
            }
        }
        if (st.activeManagerId) {
            const mgr = st.managers.find((m) => m.id === st.activeManagerId);
            parts.push(mgr ? mgr.name : "Менеджер");
        }
        return parts.join(" · ");
    }

    get foldedCount() {
        return Object.values(this.state.prefs.foldedCols || {}).filter(Boolean).length;
    }
}

patch(CrmKanbanRenderer, {
    template: "pmk_deal.CrmKanbanRenderer",
    components: {
        ...CrmKanbanRenderer.components,
        KanbanHeader: PmkKanbanHeader,
        PmkPipelineToolbar,
        PmkPipelineSidebar,
    },
});

patch(CrmKanbanRenderer.prototype, {
    setup() {
        super.setup(...arguments);
        const isPipeline = isPipelineArch(this.props.archInfo);
        if (!isPipeline) {
            useSubEnv({ pmkPipeline: false });
            return;
        }

        const pmkState = useState({
            prefs: loadPrefs(),
            activeFilter: "all",
            activeManagerId: null,
            counts: {
                all: 0,
                mine: 0,
                overdue: 0,
                no_task: 0,
                stale: 0,
                has_phone: 0,
                has_amount: 0,
            },
            customCounts: {},
            managers: [],
            stages: [],
            shownCount: 0,
            totalCount: 0,
            customizeOpen: false,
            filtersOpen: false,
        });

        const applySoon = () => {
            this._pmkSyncCards();
        };

        const persist = () => {
            savePrefs(toRaw(pmkState.prefs));
            applySoon();
        };

        const ctrl = {
            state: pmkState,
            isColumnFolded(colKey) {
                return Boolean(pmkState.prefs.foldedCols?.[colKey]);
            },
            toggleFoldColumn(colKey) {
                const next = { ...(pmkState.prefs.foldedCols || {}) };
                if (next[colKey]) {
                    delete next[colKey];
                } else {
                    next[colKey] = true;
                }
                pmkState.prefs.foldedCols = next;
                persist();
            },
            unfoldAllColumns() {
                pmkState.prefs.foldedCols = {};
                persist();
            },
            toggleSidebar() {
                pmkState.prefs.sidebarCollapsed = !pmkState.prefs.sidebarCollapsed;
                persist();
            },
            toggleField(fieldKey) {
                pmkState.prefs.fields[fieldKey] = !pmkState.prefs.fields[fieldKey];
                persist();
            },
            setFieldIcon(fieldKey, icon) {
                pmkState.prefs.icons[fieldKey] = icon;
                persist();
            },
            setFieldColor(fieldKey, colorKey) {
                if (!pmkState.prefs.fieldColors) {
                    pmkState.prefs.fieldColors = {};
                }
                pmkState.prefs.fieldColors[fieldKey] = colorKey;
                persist();
            },
            toggleHighlight(key) {
                pmkState.prefs.highlights[key] = !pmkState.prefs.highlights[key];
                persist();
            },
            setStaleDays(val) {
                const n = Math.max(1, Math.min(365, parseInt(val, 10) || 5));
                pmkState.prefs.highlights.staleDays = n;
                persist();
            },
            setHighValueAmount(val) {
                const n = Math.max(0, parseInt(val, 10) || 0);
                pmkState.prefs.highlights.highValueAmount = n;
                persist();
            },
            addCustomFilter(cf) {
                const next = [...(pmkState.prefs.customFilters || []), cf];
                pmkState.prefs.customFilters = next;
                pmkState.activeFilter = `custom:${cf.id}`;
                persist();
            },
            removeCustomFilter(id) {
                pmkState.prefs.customFilters = (pmkState.prefs.customFilters || []).filter(
                    (f) => f.id !== id
                );
                if (pmkState.activeFilter === `custom:${id}`) {
                    pmkState.activeFilter = "all";
                }
                persist();
            },
            resetPrefs() {
                const fresh = defaultPrefs();
                pmkState.prefs.fields = fresh.fields;
                pmkState.prefs.icons = fresh.icons;
                pmkState.prefs.fieldColors = fresh.fieldColors;
                pmkState.prefs.highlights = fresh.highlights;
                pmkState.prefs.foldedCols = {};
                pmkState.prefs.sidebarCollapsed = false;
                persist();
            },
            setQuickFilter(key) {
                pmkState.activeFilter = key;
                applySoon();
            },
            toggleManagerFilter(uid) {
                pmkState.activeManagerId = pmkState.activeManagerId === uid ? null : uid;
                applySoon();
            },
            resetFilters() {
                pmkState.activeFilter = "all";
                pmkState.activeManagerId = null;
                applySoon();
            },
            toggleCustomize(ev) {
                ev?.stopPropagation();
                pmkState.filtersOpen = false;
                pmkState.customizeOpen = !pmkState.customizeOpen;
            },
            toggleFiltersPopover(ev) {
                ev?.stopPropagation();
                pmkState.customizeOpen = false;
                pmkState.filtersOpen = !pmkState.filtersOpen;
            },
            closePopovers() {
                if (pmkState.customizeOpen) {
                    pmkState.customizeOpen = false;
                }
                if (pmkState.filtersOpen) {
                    pmkState.filtersOpen = false;
                }
            },
        };

        this.pmkPipelineCtrl = ctrl;
        useSubEnv({ pmkPipeline: true, pmkPipelineCtrl: ctrl });

        onMounted(() => this._pmkSyncCards());
        onPatched(() => this._pmkSyncCards());
    },

    getGroupClasses(group, isGroupProcessing) {
        let cls = super.getGroupClasses(group, isGroupProcessing);
        if (this.pmkPipelineCtrl && !group.isFolded) {
            const colKey = String(group.value ?? group.id);
            if (this.pmkPipelineCtrl.isColumnFolded(colKey)) {
                cls += " pmk-col-folded";
            }
        }
        return cls;
    },

    onGroupClick(group, ev) {
        if (this.pmkPipelineCtrl && !group.isFolded) {
            const colKey = String(group.value ?? group.id);
            if (this.pmkPipelineCtrl.isColumnFolded(colKey)) {
                ev.stopPropagation();
                this.pmkPipelineCtrl.toggleFoldColumn(colKey);
                return;
            }
        }
        return super.onGroupClick(group, ev);
    },

    _pmkSyncCards() {
        const kv = this.rootRef?.el?.closest(".o_kanban_view");
        const tb = kv?.querySelector(".pmk-pipe-toolbar");
        const nav = kv?.querySelector(".o_control_panel_navigation");
        if (tb && nav && tb.parentElement !== nav) {
            nav.prepend(tb);
        }
        const ctrl = this.pmkPipelineCtrl;
        const root = this.rootRef?.el;
        if (!ctrl || !root) {
            return;
        }
        const st = ctrl.state;
        const prefs = st.prefs;
        const hl = prefs.highlights;
        const fieldColors = prefs.fieldColors || {};
        const customFilters = prefs.customFilters || [];
        const currentUid = Number(user?.userId || 0);

        // 0. Sync stages list for «Настроить вид» stage management section
        const stages = (this.props.list?.groups || [])
            .filter((g) => !g.isFolded)
            .map((g) => ({
                key: String(g.value ?? g.id),
                name: g.displayName || "",
                count: g.count || 0,
            }));
        if (JSON.stringify(toRaw(st.stages)) !== JSON.stringify(stages)) {
            st.stages = stages;
        }

        // 1. Toggle field visibility classes on renderer root (0ms CSS toggling)
        for (const f of PMK_CARD_FIELDS) {
            root.classList.toggle(`pmk-hide-${f.key}`, !prefs.fields[f.key]);
        }

        // 2. Iterate rendered cards: update tel:, icons, row colors, highlight bars, filters, counts
        const records = root.querySelectorAll(".o_kanban_record:not(.o_kanban_ghost)");
        const counts = {
            all: 0,
            mine: 0,
            overdue: 0,
            no_task: 0,
            stale: 0,
            has_phone: 0,
            has_amount: 0,
        };
        const customCounts = {};
        for (const cf of customFilters) {
            customCounts[cf.id] = 0;
        }
        const activeCustom =
            st.activeFilter && st.activeFilter.startsWith("custom:")
                ? customFilters.find((f) => f.id === st.activeFilter.slice(7))
                : null;

        const mgrMap = new Map();
        let shown = 0;

        for (const rec of records) {
            const meta = readCardMeta(rec);
            if (!meta) {
                continue;
            }
            counts.all += 1;
            const isMine = currentUid > 0 && meta.userId === currentUid;
            const isStale = !meta.closed && (meta.rotting || meta.staleDays >= (hl.staleDays || 5));
            const isHighVal =
                !meta.closed &&
                (meta.priority >= 2 ||
                    (hl.highValueAmount > 0 && meta.revenue >= hl.highValueAmount));

            if (isMine) counts.mine += 1;
            if (meta.overdue) counts.overdue += 1;
            if (!meta.hasActivity) counts.no_task += 1;
            if (isStale) counts.stale += 1;
            if (meta.hasPhone) counts.has_phone += 1;
            if (meta.hasPrice) counts.has_amount += 1;

            for (const cf of customFilters) {
                if (matchesCustomFilter(meta, cf)) {
                    customCounts[cf.id] += 1;
                }
            }

            if (meta.userId && meta.userName) {
                const prev = mgrMap.get(meta.userId) || {
                    id: meta.userId,
                    name: meta.userName,
                    count: 0,
                };
                prev.count += 1;
                mgrMap.set(meta.userId, prev);
            }

            // Normalize tel: link
            const phoneLink = rec.querySelector("a.pmk-kc-phone");
            if (phoneLink) {
                const rawPhone = (phoneLink.textContent || "").split(/[,;]/)[0];
                const digits = rawPhone.replace(/[^+0-9]/g, "");
                if (digits) {
                    const desiredHref = `tel:${digits}`;
                    if (phoneLink.getAttribute("href") !== desiredHref) {
                        phoneLink.setAttribute("href", desiredHref);
                    }
                }
            }

            // Update custom icons & row accent colors
            for (const f of PMK_CARD_FIELDS) {
                const ico = rec.querySelector(`[data-pmk-icon="${f.key}"]`);
                if (ico) {
                    const desired = `pmk-kc-ico fa ${prefs.icons[f.key] || f.defaultIcon}`;
                    if (ico.className !== desired) {
                        ico.className = desired;
                    }
                }
                const row = rec.querySelector(`[data-pmk-row="${f.key}"]`);
                if (row) {
                    const colorKey = fieldColors[f.key] || "neutral";
                    const targetClass = `pmk-row-tone-${colorKey}`;
                    if (!row.classList.contains(targetClass)) {
                        row.classList.remove(...ROW_TONE_CLASSES);
                        if (colorKey !== "neutral") {
                            row.classList.add(targetClass);
                        }
                    }
                }
            }

            // Left highlight strip (3px): Red > Amber > Green
            let hlClass = "";
            if (hl.overdue && meta.overdue) {
                hlClass = "pmk-hl-red";
            } else if (hl.stale && isStale) {
                hlClass = "pmk-hl-amber";
            } else if (hl.highValue && isHighVal) {
                hlClass = "pmk-hl-green";
            }
            rec.classList.toggle("pmk-hl-red", hlClass === "pmk-hl-red");
            rec.classList.toggle("pmk-hl-amber", hlClass === "pmk-hl-amber");
            rec.classList.toggle("pmk-hl-green", hlClass === "pmk-hl-green");

            // Quick filter + custom filter + manager filter visibility
            let visible = true;
            if (st.activeManagerId && meta.userId !== st.activeManagerId) {
                visible = false;
            }
            if (visible) {
                if (activeCustom) {
                    visible = matchesCustomFilter(meta, activeCustom);
                } else {
                    switch (st.activeFilter) {
                        case "mine":
                            visible = isMine;
                            break;
                        case "overdue":
                            visible = meta.overdue;
                            break;
                        case "no_task":
                            visible = !meta.hasActivity;
                            break;
                        case "stale":
                            visible = isStale;
                            break;
                        case "has_phone":
                            visible = meta.hasPhone;
                            break;
                        case "has_amount":
                            visible = meta.hasPrice;
                            break;
                        default:
                            visible = true;
                    }
                }
            }
            rec.classList.toggle("pmk-card-filtered-out", !visible);
            if (visible) {
                shown += 1;
            }
        }

        // Update reactive state ONLY when values actually changed
        const managers = Array.from(mgrMap.values()).sort((a, b) => b.count - a.count);
        if (JSON.stringify(toRaw(st.counts)) !== JSON.stringify(counts)) {
            st.counts = counts;
        }
        if (JSON.stringify(toRaw(st.customCounts)) !== JSON.stringify(customCounts)) {
            st.customCounts = customCounts;
        }
        if (JSON.stringify(toRaw(st.managers)) !== JSON.stringify(managers)) {
            st.managers = managers;
        }
        if (st.shownCount !== shown) {
            st.shownCount = shown;
        }
        if (st.totalCount !== counts.all) {
            st.totalCount = counts.all;
        }
    },
});
