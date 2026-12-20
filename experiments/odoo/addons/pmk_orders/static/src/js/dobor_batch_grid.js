/** @odoo-module **/
/**
 * Быстрая таблица ввода доборных элементов (ДЭ) в окне подбора (2026-12-11).
 *
 *   • стрелки ↑ ↓ ← →, Tab / Shift+Tab, Enter → на «Наименование» следующей строки;
 *   • вставка из Excel (Ctrl+V);
 *   • развёртка понимает и число («250»), и сумму полок («20+150+30» → 200 мм, 2 гиба);
 *   • цвет покрытия можно переопределить в каждой строке отдельно;
 *   • формула цены: цена металла × коэф. + цена за гиб × кол-во гибов.
 */
import { Component, markup, onMounted, onWillRender, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { user } from "@web/core/user";
import { DoborSketchDialog } from "./dobor_sketch_dialog";

const COLS_ORDER_KEY = `pmk_dobor_cols_order_u${user.userId || 0}_v1`;
const DEFAULT_COLS = [
    { key: "title", label: "Наименование", cls: "pmk-dg__title" },
    { key: "dev_expr", label: "Развёртка, мм", cls: "pmk-dg__dev" },
    { key: "cut_mode", label: "Раскрой, мм", cls: "pmk-dg__cut" },
    { key: "bends", label: "Гибов", cls: "pmk-dg__bends" },
    { key: "length", label: "Длина, мм", cls: "pmk-dg__len" },
    { key: "sheet_id", label: "Металл", cls: "pmk-dg__sheet" },
    { key: "coating_id", label: "Цвет", cls: "pmk-dg__coat" },
    { key: "qty", label: "Кол-во", cls: "pmk-vg__qty" },
    { key: "total_m", label: "Метраж, м", cls: "pmk-dg__total-m" },
    { key: "metal_cost", label: "Металл, ₽", cls: "pmk-vg__calc" },
    { key: "price_unit", label: "Цена, ₽", cls: "pmk-vg__price" },
    { key: "total", label: "Сумма, ₽", cls: "pmk-vg__calc" },
];
function loadColsOrder() {
    try {
        const raw = window.localStorage.getItem(COLS_ORDER_KEY);
        const keys = raw ? JSON.parse(raw) : null;
        if (Array.isArray(keys) && keys.length) {
            const byKey = new Map(DEFAULT_COLS.map((c) => [c.key, c]));
            const ordered = keys.map((k) => byKey.get(k)).filter(Boolean);
            for (const c of DEFAULT_COLS) {
                if (!ordered.some((x) => x.key === c.key)) ordered.push(c);
            }
            return ordered;
        }
    } catch {}
    return DEFAULT_COLS.map((c) => ({ ...c }));
}
function saveColsOrder(cols) {
    try {
        window.localStorage.setItem(COLS_ORDER_KEY, JSON.stringify(cols.map((c) => c.key)));
    } catch {}
}

const EDIT_COLS = ["title", "dev_expr", "bends", "length", "qty", "total_m", "price_unit"];

// Стандартная сетка раскроя листа 1250 мм (кратно числу заготовок с листа)
const STD_CUTS = [
    { mm: 125, label: "125 (10/л)" },
    { mm: 138, label: "138 (9/л)" },
    { mm: 156, label: "156 (8/л)" },
    { mm: 178, label: "178 (7/л)" },
    { mm: 208, label: "208 (6/л)" },
    { mm: 250, label: "250 (5/л)" },
    { mm: 315, label: "315 (4/л)" },
    { mm: 416, label: "416 (3/л)" },
    { mm: 625, label: "625 (2/л)" },
    { mm: 1250, label: "1250 (1/л)" },
];

function roundToStdCut(devMm) {
    if (!devMm || devMm <= 0) return 0;
    for (const sc of STD_CUTS) {
        if (devMm <= sc.mm) return sc.mm;
    }
    return Math.round(devMm);
}

const TITLE_SUGGESTIONS = [
    "Отлив",
    "Парапет",
    "Конёк",
    "Уголок наружный",
    "Уголок внутренний",
    "Планка примыкания",
    "Торцевая планка",
    "Капельник",
    "Ендова",
    "Нащельник",
    "Снегозадержатель",
];

let _cachedCoatings = null;
let _cachedSheets = null;

function _prefsKey() {
    const uid = user.userId || 0;
    return `pmk_dobor_last_prefs_u${uid}`;
}

function loadLastPrefs() {
    try {
        const raw = window.localStorage.getItem(_prefsKey());
        if (!raw) return null;
        const obj = JSON.parse(raw);
        return obj && typeof obj === "object" ? obj : null;
    } catch {
        return null;
    }
}

function saveLastPrefs(prefs) {
    try {
        window.localStorage.setItem(_prefsKey(), JSON.stringify(prefs || {}));
    } catch {
        // ignore
    }
}

function calcTotalM(qtyVal, lenVal) {
    const q = Math.max(0, Math.round(parseNum(qtyVal) || 0));
    const l = Math.round(parseNum(lenVal) || 0);
    if (q > 0 && l > 0) {
        return String(Number(((q * l) / 1000).toFixed(2)));
    }
    return "";
}

function emptyRow(id, defLen = 2500, defCoatId = 0, defSheetId = 0) {
    const lenStr = defLen ? String(defLen) : "2500";
    return {
        uid: id,
        title: "",
        dev_expr: "",
        cut_mode: "",
        cut_manual: false,
        cut_mm: 0,
        bends: "",
        bends_manual: false,
        length: lenStr,
        length_manual: false,
        sheet_id: defSheetId ? String(defSheetId) : "",
        sheet_manual: false,
        coating_id: defCoatId ? String(defCoatId) : "",
        coating_manual: false,
        qty: "1",
        total_m: calcTotalM(1, lenStr),
        price_unit: "",
        price_manual: false,
        developed: 0,
        area_one: 0,
        mass_one: 0,
        metal_cost: 0,
        profile_snapshot_json: "",
        template_id: 0,
        error: "",
    };
}

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

function parseDevLocal(raw) {
    const src = String(raw ?? "").trim().replace(/,/g, ".");
    if (!src) {
        return { dev: 0, bends: 0 };
    }
    if (src.includes("+")) {
        const parts = src.split("+").map((s) => Number(s.trim()));
        if (parts.some((n) => !Number.isFinite(n) || n <= 0)) {
            return { dev: 0, bends: 0 };
        }
        return {
            dev: parts.reduce((a, b) => a + b, 0),
            bends: Math.max(0, parts.length - 1),
        };
    }
    const n = Number(src.replace(/\s+/g, ""));
    return Number.isFinite(n) && n > 0 ? { dev: n, bends: 0 } : { dev: 0, bends: 0 };
}

function m2oId(val) {
    if (!val) {
        return 0;
    }
    return Array.isArray(val) ? (val[0] || 0) : (val.id || val || 0);
}

export class DoborBatchGridField extends Component {
    static template = "pmk_orders.DoborBatchGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this.suggestions = TITLE_SUGGESTIONS;
        this.stdCuts = STD_CUTS;
        this._nextUid = 1;
        this._timer = null;
        this._lastHeaderKey = "";

        const prefs = loadLastPrefs();
        const defLen = Math.round(parseNum(prefs?.length) || parseNum(this.props.record.data.plank_length) || 2500);
        const defCoatId = prefs?.coating_id !== undefined ? Number(prefs.coating_id || 0) : m2oId(this.props.record.data.coating_id);
        const defSheetId = prefs?.sheet_id !== undefined ? Number(prefs.sheet_id || 0) : m2oId(this.props.record.data.sheet_id);
        const initial = this._loadFromProp(this.props.record.data[this.props.name], defLen, defCoatId, defSheetId);
        this.state = useState({
            sheets: _cachedSheets || [],
            coatings: _cachedCoatings || [],
            columns: loadColsOrder(),
            dragColKey: null,
            calcMethod: this.props.record.data.calc_method || "std",
            cutOpen: false,
            cutLoading: false,
            cutTab: "std",
            cutData: null,
            rows: initial.length
                ? initial
                : [
                    emptyRow(this._nextUid++, defLen, defCoatId, defSheetId),
                    emptyRow(this._nextUid++, defLen, defCoatId, defSheetId),
                ],
        });

        onMounted(async () => {
            this._lastHeaderKey = this._headerKey(this.props.record.data);
            this._syncToRecord();
            this._schedulePreview(50);
            setTimeout(() => this.focusCell(0, "title"), 40);
            if (!_cachedSheets) {
                try {
                    const sList = await this.env.services.orm.call(
                        "pmk.dobor.invoice.wizard",
                        "pmk_dobor_sheets",
                        []
                    );
                    _cachedSheets = sList || [];
                    this.state.sheets = _cachedSheets;
                } catch {
                    // ignore
                }
            }
            if (!_cachedCoatings) {
                try {
                    const list = await this.env.services.orm.call(
                        "pmk.dobor.invoice.wizard",
                        "pmk_dobor_coatings",
                        []
                    );
                    _cachedCoatings = list || [];
                    this.state.coatings = _cachedCoatings;
                } catch {
                    // ignore
                }
            }
        });

        onWillRender(() => {
            this._checkHeaderChange(this.props.record.data);
        });

        onWillUpdateProps((nextProps) => {
            this._checkHeaderChange(nextProps.record.data);
            const nextVal = nextProps.record.data[this.props.name];
            if ((!nextVal || nextVal === "[]") && this._buildBatchPayload().length > 0) {
                queueMicrotask(() => this._syncToRecord());
            }
        });
    }

    _checkHeaderChange(data) {
        const key = this._headerKey(data);
        if (!this._lastHeaderKey || key === this._lastHeaderKey) {
            return;
        }
        const prevParts = this._lastHeaderKey.split(":");
        const prevLen = Number(prevParts[2] || 2500);
        const prevCoat = Number(prevParts[1] || 0);
        const nextLen = Math.round(parseNum(data.plank_length) || 2500);
        const nextCoat = m2oId(data.coating_id);
        this._lastHeaderKey = key;
        if (nextLen !== prevLen && nextLen > 0) {
            for (const r of this.state.rows) {
                if (!r.length_manual) {
                    r.length = String(nextLen);
                }
            }
        }
        if (nextCoat !== prevCoat) {
            for (const r of this.state.rows) {
                if (!r.coating_manual) {
                    r.coating_id = nextCoat ? String(nextCoat) : "";
                }
            }
        }
        this._recalcLocal(nextLen);
        this._applyAutoPrices(data.markup_coef, data.bend_price);
        this._schedulePreview(150);
    }

    _headerKey(data) {
        const sheet = m2oId(data.sheet_id);
        const coat = m2oId(data.coating_id);
        return `${sheet}:${coat}:${data.plank_length || 2500}:${data.markup_coef || 0}:${data.bend_price || 0}`;
    }

    _defaultLen() {
        return Math.round(parseNum(this.props.record.data.plank_length) || 2500);
    }

    _defaultCoatId() {
        return m2oId(this.props.record.data.coating_id);
    }

    _defaultSheetId() {
        return m2oId(this.props.record.data.sheet_id);
    }

    _saveFirstRowPrefs() {
        const first = this.state.rows[0];
        if (!first) return;
        saveLastPrefs({
            sheet_id: Number(first.sheet_id || 0) || 0,
            coating_id: Number(first.coating_id || 0) || 0,
            length: Math.round(parseNum(first.length) || this._defaultLen()),
        });
    }

    _newInheritedRow() {
        const prev = this.state.rows[this.state.rows.length - 1];
        const len = prev ? (Math.round(parseNum(prev.length) || this._defaultLen())) : this._defaultLen();
        const coatId = prev ? Number(prev.coating_id || 0) : this._defaultCoatId();
        const sheetId = prev ? Number(prev.sheet_id || 0) : this._defaultSheetId();
        const row = emptyRow(this._nextUid++, len, coatId, sheetId);
        if (prev) {
            row.sheet_manual = Boolean(prev.sheet_id);
            row.coating_manual = Boolean(prev.coating_id);
            row.length_manual = Boolean(prev.length);
        }
        return row;
    }

    openSketch(rowIdx) {
        const row = this.state.rows[rowIdx];
        if (!row) return;
        const sheetVal = this.props.record.data.sheet_id;
        const sheetName = Array.isArray(sheetVal) ? (sheetVal[1] || "") : (sheetVal?.display_name || "");
        const defLen = this._defaultLen();
        const defCoatId = this._defaultCoatId();
        this.env.services.dialog.add(DoborSketchDialog, {
            dialogTitle: row.title ? `Эскиз: ${row.title}` : `Эскиз профиля (строка ${rowIdx + 1})`,
            initialSnapshot: row.profile_snapshot_json || "",
            initialDevExpr: row.dev_expr || "",
            title: row.title || "",
            coatingId: row.coating_id || (defCoatId ? String(defCoatId) : ""),
            coatings: this.state.coatings || [],
            sheetName,
            length: row.length || String(defLen),
            qty: row.qty || "1",
            priceUnit: row.price_unit || "",
            onApply: ({ snapshotJson, developed, bends, devExpr, templateId, title, coatingId, length, qty, priceUnit }) => {
                row.profile_snapshot_json = snapshotJson || "";
                if (templateId) {
                    row.template_id = templateId;
                }
                if (title) {
                    row.title = title;
                }
                if (coatingId !== undefined) {
                    const prevCoat = row.coating_id || "";
                    if (coatingId !== prevCoat) {
                        row.coating_id = coatingId;
                        row.coating_manual = Boolean(coatingId && Number(coatingId) !== defCoatId);
                    }
                }
                if (length) {
                    const lenNum = Math.round(parseNum(length));
                    if (lenNum > 0) {
                        row.length = String(lenNum);
                        row.length_manual = lenNum !== defLen;
                    }
                }
                if (qty) {
                    const qNum = Math.max(1, Math.round(parseNum(qty)));
                    row.qty = String(qNum);
                }
                if (priceUnit !== undefined && priceUnit !== (row.price_unit || "")) {
                    row.price_unit = priceUnit;
                    row.price_manual = Boolean(parseNum(priceUnit) > 0);
                }
                if (developed > 0) {
                    row.dev_expr = devExpr || String(Math.round(developed));
                    row.developed = developed;
                    row.bends = String(bends);
                    row.bends_manual = true;
                    if (!row.cut_manual) {
                        const std = roundToStdCut(developed);
                        row.cut_mm = std;
                        row.cut_mode = std ? String(std) : "";
                    }
                }
                this._syncToRecord();
                this._applyAutoPrices();
                this._schedulePreview(20);
            },
        });
    }

    _applyAutoPrices(rawCoef, rawBendPrice) {
        const coef = parseNum(rawCoef ?? this.props.record.data.markup_coef);
        const bendPrice = parseNum(rawBendPrice ?? this.props.record.data.bend_price);
        let changed = false;
        for (const r of this.state.rows) {
            if (r.price_manual) {
                continue;
            }
            const bends = Math.max(0, Math.round(parseNum(r.bends) || 0));
            const hasMetal = coef > 0 && r.metal_cost > 0;
            const hasBend = bendPrice > 0 && bends > 0;
            if (hasMetal || hasBend) {
                const raw = (hasMetal ? r.metal_cost * coef : 0) + (hasBend ? bendPrice * bends : 0);
                const auto = String(Math.ceil(raw));
                if (r.price_unit !== auto) {
                    r.price_unit = auto;
                    changed = true;
                }
            }
        }
        if (changed) {
            this._syncToRecord();
        }
    }

    _loadFromProp(raw, defLen, defCoatId, defSheetId = 0) {
        if (!raw) {
            return [];
        }
        try {
            const arr = JSON.parse(raw);
            if (!Array.isArray(arr)) {
                return [];
            }
            return arr.map((r) => {
                const parsed = parseDevLocal(r.dev_expr);
                const stdMm = r.cut_mm ? Number(r.cut_mm) : roundToStdCut(parsed.dev);
                const lenStr = r.length ? String(r.length) : String(defLen);
                const qtyStr = r.qty ? String(r.qty) : "1";
                return {
                    uid: r.uid || this._nextUid++,
                    sol_id: r.sol_id || 0,
                    title: r.title || "",
                    dev_expr: r.dev_expr || "",
                    cut_mode: r.cut_mode || (stdMm ? String(stdMm) : ""),
                    cut_manual: Boolean(r.cut_mode),
                    cut_mm: stdMm || parsed.dev || 0,
                    bends: r.bends !== undefined && r.bends !== "" ? String(r.bends) : (parsed.bends ? String(parsed.bends) : ""),
                    bends_manual: r.bends !== undefined && r.bends !== "",
                    length: lenStr,
                    length_manual: Boolean(r.length && Number(r.length) !== defLen),
                    sheet_id: r.sheet_id ? String(r.sheet_id) : (defSheetId ? String(defSheetId) : ""),
                    sheet_manual: Boolean(r.sheet_id && Number(r.sheet_id) !== defSheetId),
                    coating_id: r.coating_id ? String(r.coating_id) : (defCoatId ? String(defCoatId) : ""),
                    coating_manual: Boolean(r.coating_id && Number(r.coating_id) !== defCoatId),
                    qty: qtyStr,
                    total_m: r.total_m ? String(r.total_m) : calcTotalM(qtyStr, lenStr),
                    price_unit: r.price_unit ? String(r.price_unit) : "",
                    price_manual: Boolean(r.price_unit),
                    developed: parsed.dev,
                    area_one: 0,
                    mass_one: 0,
                    metal_cost: 0,
                    profile_snapshot_json: r.profile_snapshot_json || "",
                    template_id: Number(r.template_id || 0) || 0,
                    error: "",
                };
            });
        } catch {
            return [];
        }
    }

    _buildBatchPayload() {
        const defLen = this._defaultLen();
        const defCoatId = this._defaultCoatId();
        const defSheetId = this._defaultSheetId();
        return this.state.rows
            .map((r) => ({
                sol_id: Number(r.sol_id || 0),
                title: String(r.title || "").trim(),
                dev_expr: String(r.dev_expr || "").trim(),
                cut_mm: Number(r.cut_mm || 0),
                cut_mode: String(r.cut_mode || ""),
                bends: Math.max(0, Math.round(parseNum(r.bends) || 0)),
                length: Math.round(parseNum(r.length) || defLen),
                sheet_id: Number(r.sheet_id || 0) || defSheetId || 0,
                coating_id: Number(r.coating_id || 0) || defCoatId || 0,
                qty: Math.max(1, Math.round(parseNum(r.qty) || 1)),
                price_unit: parseNum(r.price_unit),
                profile_snapshot_json: String(r.profile_snapshot_json || ""),
                template_id: Number(r.template_id || 0) || 0,
            }))
            .filter((r) => r.dev_expr.length > 0 || r.cut_mm > 0);
    }

    _syncToRecord(extraFields = null) {
        const json = JSON.stringify(this._buildBatchPayload());
        const updates = extraFields ? { ...extraFields } : {};
        if (this.props.record.data[this.props.name] !== json) {
            updates[this.props.name] = json;
        }
        if (Object.keys(updates).length) {
            return this.props.record.update(updates);
        }
        return Promise.resolve();
    }

    onGridFocusOut() {
        this._syncToRecord();
    }

    _recalcLocal(overrideLen) {
        const defLen = overrideLen || this._defaultLen();
        for (const r of this.state.rows) {
            const { dev, bends } = parseDevLocal(r.dev_expr);
            const len = Math.round(parseNum(r.length) || defLen);
            if (!r.bends_manual && bends > 0) {
                r.bends = String(bends);
            }
            if (dev > 0 && len > 0) {
                r.developed = dev;
                if (!r.cut_manual) {
                    if (this.state.calcMethod !== "std") {
                        r.cut_mm = dev;
                        r.cut_mode = "fact";
                    } else {
                        const std = roundToStdCut(dev);
                        r.cut_mm = std;
                        r.cut_mode = std ? String(std) : "";
                    }
                } else if (r.cut_mode === "fact") {
                    r.cut_mm = dev;
                } else {
                    r.cut_mm = parseNum(r.cut_mode) || dev;
                }
                const calcMm = r.cut_mm > 0 ? r.cut_mm : dev;
                r.area_one = (calcMm / 1000) * (len / 1000);
            } else {
                r.developed = 0;
                if (!r.cut_manual) {
                    r.cut_mm = 0;
                    r.cut_mode = "";
                }
                r.area_one = 0;
                r.mass_one = 0;
                r.metal_cost = 0;
                r.error = "";
            }
        }
    }

    _schedulePreview(delay = 260) {
        if (this._timer) {
            clearTimeout(this._timer);
        }
        this._timer = setTimeout(() => this._fetchPreview(), delay);
    }

    async _fetchPreview() {
        const data = this.props.record.data;
        const sheetId = m2oId(data.sheet_id) || false;
        const coatingId = m2oId(data.coating_id) || false;
        const orderId = m2oId(data.order_id) || false;
        const defLen = this._defaultLen();

        const req = this.state.rows.map((r) => ({
            uid: r.uid,
            dev_expr: String(r.dev_expr || "").trim(),
            cut_mm: Number(r.cut_mm || 0),
            length: Math.round(parseNum(r.length) || defLen),
            sheet_id: Number(r.sheet_id || 0) || 0,
            coating_id: Number(r.coating_id || 0) || 0,
        }));
        if (!req.some((r) => r.dev_expr.length > 0)) {
            return;
        }
        try {
            const res = await this.env.services.orm.call(
                "pmk.dobor.invoice.wizard",
                "pmk_preview_batch",
                [req, sheetId, coatingId, defLen, orderId]
            );
            const byUid = new Map((res || []).map((item) => [item.uid, item]));
            for (const r of this.state.rows) {
                const info = byUid.get(r.uid);
                if (info) {
                    r.developed = info.developed || 0;
                    r.area_one = info.area_one || 0;
                    r.mass_one = info.mass_one || 0;
                    r.metal_cost = info.metal_cost || 0;
                    r.error = info.error || "";
                }
            }
            this._applyAutoPrices();
        } catch {
            // тихо игнорируем при быстром закрытии
        }
    }

    rowTotal(r) {
        const qty = Math.max(0, Math.round(parseNum(r.qty) || 0));
        const price = parseNum(r.price_unit);
        return qty * price;
    }

    get totals() {
        let qty = 0;
        let areaM2 = 0;
        let massKg = 0;
        let metalCost = 0;
        let amount = 0;
        for (const r of this.state.rows) {
            if (!String(r.dev_expr || "").trim() || r.error || r.developed <= 0) {
                continue;
            }
            const q = Math.max(1, Math.round(parseNum(r.qty) || 1));
            qty += q;
            areaM2 += (r.area_one || 0) * q;
            massKg += (r.mass_one || 0) * q;
            metalCost += (r.metal_cost || 0) * q;
            amount += this.rowTotal(r);
        }
        return { qty, areaM2, massKg, metalCost, amount };
    }

    fmt(val, dec = 2) {
        if (!val) {
            return "";
        }
        return val.toLocaleString("ru-RU", {
            minimumFractionDigits: dec,
            maximumFractionDigits: dec,
        });
    }

    async setCalcMethod(method) {
        if (this.state.calcMethod === method) return;
        this.state.calcMethod = method;
        for (const r of this.state.rows) {
            r.cut_manual = false;
            r.price_manual = false;
            if (method === "std") {
                const std = roundToStdCut(r.developed);
                r.cut_mode = std ? String(std) : "";
                r.cut_mm = std;
            } else {
                r.cut_mode = "fact";
                r.cut_mm = r.developed || 0;
            }
        }
        this._recalcLocal();
        await this._syncToRecord({ calc_method: method });
        if (method === "std") {
            this._schedulePreview(50);
        } else {
            this.state.cutTab = method === "coil_fact" ? "coil" : "std";
            await this.refreshCutPreview();
        }
    }

    async toggleCutPreview() {
        if (this.state.cutOpen) {
            this.state.cutOpen = false;
            return;
        }
        this.state.cutOpen = true;
        await this.refreshCutPreview();
    }

    _applyCutRowCosts(res) {
        if (!res || !res.ok || !res.row_costs || this.state.calcMethod === "std") {
            return;
        }
        const key = this.state.calcMethod === "coil_fact" ? "coil_metal_cost" : "stock_metal_cost";
        let changed = false;
        for (const r of this.state.rows) {
            const rc = res.row_costs[r.uid] || res.row_costs[String(r.uid)];
            if (rc && rc[key] !== undefined) {
                r.metal_cost = rc[key];
                changed = true;
            }
        }
        if (changed) {
            this._applyAutoPrices();
            this._syncToRecord();
            if (this.state.calcMethod !== "std") {
                this.refreshCutPreview();
            }
        }
    }

    async refreshCutPreview() {
        const d = this.props.record.data;
        const sheetId = Array.isArray(d.sheet_id) ? d.sheet_id[0] : (d.sheet_id?.id || d.sheet_id || 0);
        const coatingId = Array.isArray(d.coating_id) ? d.coating_id[0] : (d.coating_id?.id || d.coating_id || 0);
        const defLen = Math.round(parseNum(d.plank_length) || 2500);
        const orderId = Array.isArray(d.order_id) ? d.order_id[0] : (d.order_id?.id || d.order_id || false);
        const req = this.state.rows
            .filter((r) => String(r.dev_expr || "").trim())
            .map((r) => ({
                uid: r.uid,
                title: r.title || "",
                dev_expr: r.dev_expr || "",
                length: Math.round(parseNum(r.length) || defLen),
                sheet_id: Number(r.sheet_id || 0) || sheetId || 0,
                coating_id: Number(r.coating_id || 0) || coatingId || 0,
                qty: Math.max(1, Math.round(parseNum(r.qty) || 1)),
            }));
        if (!req.length) {
            this.state.cutData = { ok: false, error: "Введите хотя бы одну позицию с развёрткой." };
            return;
        }
        this.state.cutLoading = true;
        try {
            const res = await this.env.services.orm.call(
                "pmk.dobor.invoice.wizard",
                "pmk_preview_cut",
                [req, sheetId, coatingId, defLen, orderId]
            );
            if (res && res.ok) {
                for (const key of ["std", "coil"]) {
                    if (res[key] && res[key].svgs) {
                        res[key].svgs = res[key].svgs.map((s) => ({ ...s, html: markup(s.svg) }));
                    }
                }
            }
            this.state.cutData = res || { ok: false, error: "Нет данных раскроя" };
            this._applyCutRowCosts(res);
        } catch (e) {
            this.state.cutData = { ok: false, error: "Ошибка расчёта раскроя" };
        } finally {
            this.state.cutLoading = false;
        }
    }

    setCutTab(tab) {
        this.state.cutTab = tab;
    }

    onCutChange(index, ev) {
        const r = this.state.rows[index];
        const val = ev.target.value;
        r.cut_mode = val;
        r.cut_manual = Boolean(val);
        if (val === "fact") {
            r.cut_mm = r.developed || 0;
        } else if (val) {
            const mm = Number(val) || 0;
            r.cut_mm = mm;
            // Если фактическая развёртка ещё не введена — подставляем стандарт сразу
            if (!String(r.dev_expr || "").trim() && mm > 0) {
                r.dev_expr = String(mm);
            }
        } else {
            r.cut_manual = false;
            r.cut_mm = roundToStdCut(r.developed);
        }
        r.price_manual = false;
        this._recalcLocal();
        this._syncToRecord();
        this._schedulePreview(120);
    }

    onDevBlur(index) {
        const r = this.state.rows[index];
        if (!r) {
            return;
        }
        const raw = String(r.dev_expr || "").trim();
        if (!raw.includes("+")) {
            return;
        }
        const { dev, bends } = parseDevLocal(raw);
        if (dev > 0) {
            if (!r.bends_manual && bends > 0) {
                r.bends = String(bends);
            }
            r.dev_expr = Number.isInteger(dev)
                ? String(dev)
                : String(Math.round(dev * 10) / 10).replace(".", ",");
            this._recalcLocal();
            this._applyAutoPrices();
            this._syncToRecord();
            this._schedulePreview(100);
        }
    }

    onInput(index, col, ev) {
        const r = this.state.rows[index];
        r[col] = ev.target.value;
        if (col === "price_unit") {
            r.price_manual = ev.target.value.trim() !== "";
        } else if (col === "bends") {
            r.bends_manual = ev.target.value.trim() !== "";
            this._applyAutoPrices();
        } else if (col === "length") {
            r.length_manual = ev.target.value.trim() !== "";
            r.total_m = calcTotalM(r.qty, r.length);
            if (index === 0) {
                this._saveFirstRowPrefs();
            }
            this._recalcLocal();
            this._schedulePreview(240);
        } else if (col === "qty") {
            r.total_m = calcTotalM(r.qty, r.length);
            if (this.state.calcMethod !== "std") {
                this._schedulePreview(240);
            }
        } else if (col === "total_m") {
            const tm = parseNum(ev.target.value);
            const len = Math.round(parseNum(r.length) || this._defaultLen());
            if (tm > 0 && len > 0) {
                r.qty = String(Math.max(1, Math.ceil(tm / (len / 1000))));
            }
            if (this.state.calcMethod !== "std") {
                this._schedulePreview(240);
            }
        } else if (col === "dev_expr") {
            this._recalcLocal();
            this._applyAutoPrices();
            this._schedulePreview(240);
        }
        this._syncToRecord();
    }

    onSheetChange(index, ev) {
        const r = this.state.rows[index];
        r.sheet_id = ev.target.value;
        r.sheet_manual = ev.target.value !== "";
        if (index === 0) {
            this._saveFirstRowPrefs();
        }
        this._syncToRecord();
        this._schedulePreview(80);
    }

    onCoatingChange(index, ev) {
        const r = this.state.rows[index];
        r.coating_id = ev.target.value;
        r.coating_manual = ev.target.value !== "";
        if (index === 0) {
            this._saveFirstRowPrefs();
        }
        this._syncToRecord();
        this._schedulePreview(80);
    }

    onPaste(index, col, ev) {
        const text = ev.clipboardData?.getData("text/plain") || "";
        if (!text.includes("\n") && !text.includes("\t")) {
            return;
        }
        ev.preventDefault();
        const defLen = this._defaultLen();
        const defCoatId = this._defaultCoatId();
        const lines = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const editCols = this._orderedEditCols();
        const startCol = editCols.indexOf(col);
        lines.forEach((line, offset) => {
            const parts = line.split(/\t/).map((s) => s.trim()).filter(Boolean);
            const idx = index + offset;
            while (this.state.rows.length <= idx) {
                this.state.rows.push(emptyRow(this._nextUid++, defLen, defCoatId));
            }
            parts.forEach((val, ci) => {
                const targetCol = editCols[startCol + ci];
                if (targetCol) {
                    this.state.rows[idx][targetCol] = val;
                    if (targetCol === "length") {
                        this.state.rows[idx].length_manual = true;
                    }
                    if (targetCol === "bends") {
                        this.state.rows[idx].bends_manual = true;
                    }
                    if (targetCol === "price_unit") {
                        this.state.rows[idx].price_manual = true;
                    }
                }
            });
        });
        this._recalcLocal();
        this._syncToRecord();
        this._schedulePreview(100);
    }

    _orderedEditCols() {
        const editSet = new Set(EDIT_COLS);
        const ordered = (this.state.columns || []).map((c) => c.key).filter((k) => editSet.has(k));
        return ordered.length ? ordered : EDIT_COLS;
    }

    onKeydown(index, col, ev) {
        const editCols = this._orderedEditCols();
        const colIdx = editCols.indexOf(col);
        const input = ev.target;
        const defLen = this._defaultLen();
        const defCoatId = this._defaultCoatId();

        if (ev.key === "ArrowDown") {
            ev.preventDefault();
            if (index + 1 >= this.state.rows.length) {
                this.state.rows.push(this._newInheritedRow());
            }
            this.focusCell(index + 1, col);
        } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            if (index > 0) {
                this.focusCell(index - 1, col);
            }
        } else if (ev.key === "ArrowRight") {
            if (input.selectionStart === input.value.length && input.selectionEnd === input.value.length) {
                ev.preventDefault();
                if (colIdx + 1 < editCols.length) {
                    this.focusCell(index, editCols[colIdx + 1]);
                } else if (index + 1 < this.state.rows.length) {
                    this.focusCell(index + 1, editCols[0]);
                }
            }
        } else if (ev.key === "ArrowLeft") {
            if (input.selectionStart === 0 && input.selectionEnd === 0) {
                ev.preventDefault();
                if (colIdx > 0) {
                    this.focusCell(index, editCols[colIdx - 1]);
                } else if (index > 0) {
                    this.focusCell(index - 1, editCols[editCols.length - 1]);
                }
            }
        } else if (ev.key === "Enter") {
            ev.preventDefault();
            if (index + 1 >= this.state.rows.length) {
                this.state.rows.push(this._newInheritedRow());
            }
            this.focusCell(index + 1, "title");
        } else if (ev.key === "Tab" && !ev.shiftKey && colIdx === editCols.length - 1) {
            if (index + 1 >= this.state.rows.length) {
                ev.preventDefault();
                this.state.rows.push(this._newInheritedRow());
                this.focusCell(index + 1, editCols[0]);
            }
        }
    }

    addRow() {
        this.state.rows.push(this._newInheritedRow());
        this.focusCell(this.state.rows.length - 1, "title");
    }

    onColDragStart(key, ev) {
        this.state.dragColKey = key;
        if (ev?.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            ev.dataTransfer.setData("text/plain", key);
        }
    }

    onColDrop(targetKey, ev) {
        const fromKey = this.state.dragColKey || ev?.dataTransfer?.getData("text/plain");
        this.state.dragColKey = null;
        if (!fromKey || fromKey === targetKey) return;
        const cols = [...this.state.columns];
        const fromIdx = cols.findIndex((c) => c.key === fromKey);
        const toIdx = cols.findIndex((c) => c.key === targetKey);
        if (fromIdx < 0 || toIdx < 0) return;
        const [moved] = cols.splice(fromIdx, 1);
        cols.splice(toIdx, 0, moved);
        this.state.columns = cols;
        saveColsOrder(cols);
    }

    resetColsOrder() {
        const def = DEFAULT_COLS.map((c) => ({ ...c }));
        this.state.columns = def;
        saveColsOrder(def);
    }

    removeRow(index) {
        const defLen = this._defaultLen();
        const defCoatId = this._defaultCoatId();
        if (this.state.rows.length <= 1) {
            this.state.rows[0] = emptyRow(this._nextUid++, defLen, defCoatId);
        } else {
            this.state.rows.splice(index, 1);
        }
        this._syncToRecord();
        this._schedulePreview(100);
    }

    focusCell(index, col) {
        setTimeout(() => {
            const el = this.root.el?.querySelector(
                `input[data-row="${index}"][data-col="${col}"]`
            );
            if (el) {
                el.focus();
                el.select();
            }
        }, 0);
    }
}

registry.category("fields").add("pmk_dobor_batch_grid", {
    component: DoborBatchGridField,
    supportedTypes: ["text", "char"],
});
