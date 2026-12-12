/** @odoo-module **/
/**
 * Быстрая таблица ввода металлических пластин (лазерная резка) в окне подбора (2026-12-11).
 *
 *   • разные толщины (и стали) в одном заказе — выбор в каждой строке или вставка «300х400х14»;
 *   • выделение строк чекбоксами и массовая корректировка (толщина, сталь, кол-во, сброс цен, удаление);
 *   • два способа расчёта (из шапки):
 *       - «По резу и проколам»: металл × коэф.металла + рез (м) × тариф реза + проколы × тариф пробивки;
 *       - «По весу (с коэф.)»: металл × коэф. по весу;
 *   • стрелки ↑ ↓ ← →, Tab / Shift+Tab, Enter → на «Ширину» следующей строки, Ctrl+V из Excel.
 */
import { Component, onMounted, onWillRender, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

function emptyRow(id) {
    return {
        uid: id,
        selected: false,
        width: "",
        length: "",
        sheet_id: 0, // 0 = как в шапке
        steel: "",   // "" = как в шапке
        holes_expr: "",
        pierces: "",
        pierces_manual: false,
        pierces_auto: 0,
        qty: "1",
        price_unit: "",
        price_manual: false,
        area_one: 0,
        mass_one: 0,
        cut_m: 0,
        metal_cost: 0,
        cut_rate: 0,
        pierce_rate: 0,
        error: "",
    };
}

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

function parseHolesLocal(raw) {
    const m = String(raw || "").trim().match(/^(\d+)\s*[хx×*]\s*(\d+(?:[.,]\d+)?)$/);
    if (!m) {
        return { cnt: 0, dia: 0 };
    }
    return { cnt: Number(m[1]) || 0, dia: parseNum(m[2]) };
}

function m2oId(val) {
    if (!val) {
        return 0;
    }
    return Array.isArray(val) ? (val[0] || 0) : (val.id || val || 0);
}

export class PlateBatchGridField extends Component {
    static template = "pmk_orders.PlateBatchGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._timer = null;
        this._lastHeaderKey = "";

        const initial = this._loadFromProp(this.props.record.data[this.props.name]);
        this.state = useState({
            rows: initial.length ? initial : [emptyRow(this._nextUid++), emptyRow(this._nextUid++)],
            sheets: [],
            steels: ["Ст3", "09Г2С", "10ХСНД", "08пс"],
            bulkSheetId: 0,
            bulkSteel: "",
            bulkQty: "",
        });

        onMounted(async () => {
            this._lastHeaderKey = this._headerKey(this.props.record.data);
            await this._loadOptions();
            this._syncToRecord();
            this._schedulePreview(40);
            setTimeout(() => this.focusCell(0, "width"), 40);
        });

        onWillRender(() => {
            this._checkHeaderChange(this.props.record.data);
        });

        onWillUpdateProps((nextProps) => {
            this._checkHeaderChange(nextProps.record.data);
        });
    }

    get calcMethod() {
        return this.props.record.data.calc_method || "cut";
    }

    get editCols() {
        return ["width", "length", "holes_expr", "qty", "price_unit"];
    }

    get selectedCount() {
        return this.state.rows.filter((r) => r.selected).length;
    }

    get allSelected() {
        return this.state.rows.length > 0 && this.state.rows.every((r) => r.selected);
    }

    get defaultSheetLabel() {
        const sid = m2oId(this.props.record.data.sheet_id);
        const found = this.state.sheets.find((s) => s.id === sid);
        return found ? `Как в шапке (${found.label})` : "Как в шапке";
    }

    async _loadOptions() {
        try {
            const data = this.props.record.data;
            const res = await this.env.services.orm.call(
                "pmk.plate.invoice.wizard",
                "pmk_get_plate_options",
                [m2oId(data.order_id) || false, m2oId(data.tariff_id) || false]
            );
            if (res?.sheets) {
                this.state.sheets = res.sheets;
            }
            if (res?.steels) {
                this.state.steels = res.steels;
            }
        } catch {
            // игнорируем при закрытии
        }
    }

    _headerKey(data) {
        return [
            data.calc_method || "cut",
            m2oId(data.sheet_id),
            data.steel || "Ст3",
            m2oId(data.tariff_id),
            data.metal_coef ?? 1,
            data.markup_coef ?? 0,
        ].join(":");
    }

    _checkHeaderChange(data) {
        const key = this._headerKey(data);
        if (!this._lastHeaderKey || key === this._lastHeaderKey) {
            return;
        }
        this._lastHeaderKey = key;
        this._applyAutoPrices(data);
        this._schedulePreview(120);
    }

    _rowPierces(r) {
        return r.pierces_auto || 0;
    }

    _applyAutoPrices(dataArg) {
        const data = dataArg || this.props.record.data;
        const method = data.calc_method || "cut";
        const metalCoef = parseNum(data.metal_coef);
        const weightCoef = parseNum(data.markup_coef);
        let changed = false;

        for (const r of this.state.rows) {
            if (r.price_manual) {
                continue;
            }
            let raw = 0;
            if (method === "weight") {
                if (weightCoef > 0 && r.metal_cost > 0) {
                    raw = r.metal_cost * weightCoef;
                }
            } else {
                const mPart = metalCoef > 0 && r.metal_cost > 0 ? r.metal_cost * metalCoef : 0;
                const cPart = r.cut_rate > 0 && r.cut_m > 0 ? r.cut_m * r.cut_rate : 0;
                const pCnt = this._rowPierces(r);
                const pPart = r.pierce_rate > 0 && pCnt > 0 ? pCnt * r.pierce_rate : 0;
                raw = mPart + cPart + pPart;
            }
            const auto = raw > 0 ? String(Math.ceil(raw)) : "";
            if (r.price_unit !== auto) {
                r.price_unit = auto;
                changed = true;
            }
        }
        if (changed) {
            this._syncToRecord();
        }
    }

    _loadFromProp(raw) {
        if (!raw) {
            return [];
        }
        try {
            const arr = JSON.parse(raw);
            if (!Array.isArray(arr)) {
                return [];
            }
            return arr.map((r) => ({
                ...emptyRow(this._nextUid++),
                width: r.width ? String(r.width) : "",
                length: r.length ? String(r.length) : "",
                sheet_id: Number(r.sheet_id || 0),
                steel: r.steel || "",
                holes_expr: r.holes_expr || "",
                pierces: r.pierces ? String(r.pierces) : "",
                pierces_manual: Boolean(r.pierces),
                qty: r.qty ? String(r.qty) : "1",
                price_unit: r.price_unit ? String(r.price_unit) : "",
                price_manual: Boolean(r.price_unit),
            }));
        } catch {
            return [];
        }
    }

    _syncToRecord() {
        const payload = this.state.rows
            .map((r) => ({
                width: Math.round(parseNum(r.width)),
                length: Math.round(parseNum(r.length)),
                sheet_id: Number(r.sheet_id || 0),
                steel: r.steel || "",
                holes_expr: String(r.holes_expr || "").trim(),
                pierces: r.pierces_manual ? Math.max(0, Math.round(parseNum(r.pierces))) : 0,
                qty: Math.max(1, Math.round(parseNum(r.qty) || 1)),
                price_unit: parseNum(r.price_unit),
            }))
            .filter((r) => r.width > 0 && r.length > 0);
        const json = JSON.stringify(payload);
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }

    _recalcLocal() {
        for (const r of this.state.rows) {
            const w = Math.round(parseNum(r.width));
            const l = Math.round(parseNum(r.length));
            if (w > 0 && l > 0) {
                r.area_one = (w * l) / 1000000;
                const { cnt, dia } = parseHolesLocal(r.holes_expr);
                let cut = (2 * (w + l)) / 1000;
                let pAuto = 1;
                if (cnt > 0 && dia > 0) {
                    cut += (cnt * Math.PI * dia) / 1000;
                    pAuto += cnt;
                }
                r.cut_m = Math.round(cut * 100) / 100;
                r.pierces_auto = pAuto;
                if (!r.pierces_manual) {
                    r.pierces = String(pAuto);
                }
            } else {
                r.area_one = 0;
                r.mass_one = 0;
                r.cut_m = 0;
                r.pierces_auto = 0;
                if (!r.pierces_manual) {
                    r.pierces = "";
                }
                r.metal_cost = 0;
                r.error = "";
            }
        }
    }

    _schedulePreview(delay = 220) {
        if (this._timer) {
            clearTimeout(this._timer);
        }
        this._timer = setTimeout(() => this._fetchPreview(), delay);
    }

    async _fetchPreview() {
        const data = this.props.record.data;
        const defaultSheetId = m2oId(data.sheet_id) || false;
        const defaultSteel = data.steel || "Ст3";
        const orderId = m2oId(data.order_id) || false;
        const tariffId = m2oId(data.tariff_id) || false;

        const req = this.state.rows.map((r) => ({
            uid: r.uid,
            width: Math.round(parseNum(r.width)),
            length: Math.round(parseNum(r.length)),
            sheet_id: Number(r.sheet_id || 0),
            steel: r.steel || "",
            holes_expr: String(r.holes_expr || "").trim(),
        }));
        if (!req.some((r) => r.width > 0 && r.length > 0)) {
            return;
        }
        try {
            const res = await this.env.services.orm.call(
                "pmk.plate.invoice.wizard",
                "pmk_preview_batch",
                [req, defaultSheetId, defaultSteel, orderId, tariffId]
            );
            const byUid = new Map((res || []).map((item) => [item.uid, item]));
            for (const r of this.state.rows) {
                const info = byUid.get(r.uid);
                if (info) {
                    r.area_one = info.area_one || 0;
                    r.mass_one = info.mass_one || 0;
                    r.cut_m = info.cut_m || 0;
                    r.pierces_auto = info.pierces_auto || 0;
                    if (!r.pierces_manual && info.pierces_auto) {
                        r.pierces = String(info.pierces_auto);
                    }
                    r.metal_cost = info.metal_cost || 0;
                    r.cut_rate = info.cut_rate || 0;
                    r.pierce_rate = info.pierce_rate || 0;
                    r.error = info.error || "";
                }
            }
            this._applyAutoPrices();
        } catch {
            // тихо игнорируем при закрытии
        }
    }

    _findSheetIdByThickness(thick) {
        if (!thick || thick <= 0) {
            return 0;
        }
        const smooth = this.state.sheets.find(
            (s) => s.sheet_type === "Гладкий" && Math.abs(s.thickness_mm - thick) < 0.01
        );
        if (smooth) {
            return smooth.id;
        }
        const any = this.state.sheets.find((s) => Math.abs(s.thickness_mm - thick) < 0.01);
        return any ? any.id : 0;
    }

    // ── Выделение и массовые правки ──────────────────────────────────────
    toggleAll(ev) {
        const checked = Boolean(ev.target.checked);
        for (const r of this.state.rows) {
            r.selected = checked;
        }
    }

    toggleRow(index, ev) {
        this.state.rows[index].selected = Boolean(ev.target.checked);
    }

    onBulkSheetChange(ev) {
        this.state.bulkSheetId = Number(ev.target.value || 0);
    }

    onBulkSteelChange(ev) {
        this.state.bulkSteel = ev.target.value || "";
    }

    onBulkQtyInput(ev) {
        this.state.bulkQty = ev.target.value;
    }

    applyBulkSheet() {
        const sid = Number(this.state.bulkSheetId || 0);
        for (const r of this.state.rows) {
            if (r.selected) {
                r.sheet_id = sid;
            }
        }
        this._syncToRecord();
        this._schedulePreview(40);
    }

    applyBulkSteel() {
        const st = this.state.bulkSteel || "";
        for (const r of this.state.rows) {
            if (r.selected) {
                r.steel = st;
            }
        }
        this._syncToRecord();
        this._schedulePreview(40);
    }

    applyBulkQty() {
        const q = Math.max(1, Math.round(parseNum(this.state.bulkQty)));
        if (!q) {
            return;
        }
        for (const r of this.state.rows) {
            if (r.selected) {
                r.qty = String(q);
            }
        }
        this._syncToRecord();
    }

    resetBulkPrices() {
        for (const r of this.state.rows) {
            if (r.selected) {
                r.price_manual = false;
            }
        }
        this._applyAutoPrices();
    }

    deleteSelectedRows() {
        const remaining = this.state.rows.filter((r) => !r.selected);
        this.state.rows = remaining.length ? remaining : [emptyRow(this._nextUid++)];
        this._syncToRecord();
        this._schedulePreview(40);
    }

    // ── Редактирование ячеек ─────────────────────────────────────────────
    onRowSheetChange(index, ev) {
        this.state.rows[index].sheet_id = Number(ev.target.value || 0);
        this._syncToRecord();
        this._schedulePreview(60);
    }

    rowTotal(r) {
        const qty = Math.max(0, Math.round(parseNum(r.qty) || 0));
        const price = parseNum(r.price_unit);
        return qty * price;
    }

    rateTitle(r) {
        if (this.calcMethod !== "cut") {
            return "";
        }
        if (!r.cut_rate && !r.pierce_rate) {
            return "Тариф резки не задан для этой толщины";
        }
        return `Тариф: ${r.cut_rate} ₽/м · пробивка ${r.pierce_rate} ₽/шт`;
    }

    get totals() {
        let qty = 0;
        let areaM2 = 0;
        let massKg = 0;
        let cutM = 0;
        let pierces = 0;
        let metalCost = 0;
        let cutCost = 0;
        let pierceCost = 0;
        let amount = 0;
        for (const r of this.state.rows) {
            const w = Math.round(parseNum(r.width));
            const l = Math.round(parseNum(r.length));
            if (w <= 0 || l <= 0 || r.error) {
                continue;
            }
            const q = Math.max(1, Math.round(parseNum(r.qty) || 1));
            const rCutM = (r.cut_m || 0) * q;
            const rPierces = this._rowPierces(r) * q;
            qty += q;
            areaM2 += (r.area_one || 0) * q;
            massKg += (r.mass_one || 0) * q;
            cutM += rCutM;
            pierces += rPierces;
            metalCost += (r.metal_cost || 0) * q;
            cutCost += rCutM * (r.cut_rate || 0);
            pierceCost += rPierces * (r.pierce_rate || 0);
            amount += this.rowTotal(r);
        }
        return {
            qty,
            areaM2,
            massKg,
            cutM,
            pierces,
            metalCost,
            cutCost,
            pierceCost,
            workCost: cutCost + pierceCost,
            amount,
        };
    }

    get summaryBySheet() {
        const data = this.props.record.data;
        const defSid = m2oId(data.sheet_id);
        const defSteel = data.steel || "Ст3";
        const groups = new Map();

        for (const r of this.state.rows) {
            const w = Math.round(parseNum(r.width));
            const l = Math.round(parseNum(r.length));
            if (w <= 0 || l <= 0 || r.error) {
                continue;
            }
            const sid = Number(r.sheet_id || 0) || defSid;
            const steel = r.steel || defSteel;
            const key = `${sid}|${steel}`;
            if (!groups.has(key)) {
                const sObj = this.state.sheets.find((s) => s.id === sid);
                const sheetName = sObj ? `Лист ${sObj.label}` : "Лист";
                groups.set(key, {
                    key,
                    label: `${sheetName}, ${steel}`,
                    thickness: sObj ? sObj.thickness_mm : 999,
                    positions: 0,
                    qty: 0,
                    areaM2: 0,
                    massKg: 0,
                    cutM: 0,
                    pierces: 0,
                    metalCost: 0,
                    cutCost: 0,
                    pierceCost: 0,
                    workCost: 0,
                    amount: 0,
                    cutRate: r.cut_rate || 0,
                    pierceRate: r.pierce_rate || 0,
                });
            }
            const g = groups.get(key);
            const q = Math.max(1, Math.round(parseNum(r.qty) || 1));
            const rCutM = (r.cut_m || 0) * q;
            const rPierces = this._rowPierces(r) * q;
            g.positions += 1;
            g.qty += q;
            g.areaM2 += (r.area_one || 0) * q;
            g.massKg += (r.mass_one || 0) * q;
            g.cutM += rCutM;
            g.pierces += rPierces;
            g.metalCost += (r.metal_cost || 0) * q;
            const cCost = rCutM * (r.cut_rate || 0);
            const pCost = rPierces * (r.pierce_rate || 0);
            g.cutCost += cCost;
            g.pierceCost += pCost;
            g.workCost += cCost + pCost;
            g.amount += this.rowTotal(r);
            if (!g.cutRate && r.cut_rate) {
                g.cutRate = r.cut_rate;
            }
            if (!g.pierceRate && r.pierce_rate) {
                g.pierceRate = r.pierce_rate;
            }
        }
        return [...groups.values()].sort((a, b) => a.thickness - b.thickness || a.label.localeCompare(b.label));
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

    onInput(index, col, ev) {
        const r = this.state.rows[index];
        r[col] = ev.target.value;
        if (col === "price_unit") {
            r.price_manual = ev.target.value.trim() !== "";
        } else if (col === "pierces") {
            r.pierces_manual = ev.target.value.trim() !== "";
            this._applyAutoPrices();
        } else if (col === "width" || col === "length" || col === "holes_expr") {
            this._recalcLocal();
            this._applyAutoPrices();
            this._schedulePreview(220);
        }
        this._syncToRecord();
    }

    onPaste(index, col, ev) {
        const text = ev.clipboardData?.getData("text/plain") || "";
        if (!text.includes("\n") && !text.includes("\t") && !/\d+\s*[xх×*]\s*\d+\s*[xх×*]\s*\d/i.test(text)) {
            return;
        }
        ev.preventDefault();
        const lines = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const cols = this.editCols;
        const startCol = cols.indexOf(col);
        lines.forEach((line, offset) => {
            const idx = index + offset;
            while (this.state.rows.length <= idx) {
                this.state.rows.push(emptyRow(this._nextUid++));
            }
            const row = this.state.rows[idx];
            // Распознавание «300х400х10» (Ш×Д×Толщина)
            const m3 = line.match(/^(\d{2,5})\s*[xх×*]\s*(\d{2,5})\s*[xх×*]\s*(\d+(?:[.,]\d+)?)(?:\s+(\d+))?$/i);
            if (col === "width" && m3) {
                row.width = m3[1];
                row.length = m3[2];
                const sid = this._findSheetIdByThickness(parseNum(m3[3]));
                if (sid) {
                    row.sheet_id = sid;
                }
                if (m3[4]) {
                    row.qty = m3[4];
                }
                return;
            }
            const parts = line.split(/\t|[xх×*]/i).map((s) => s.trim()).filter(Boolean);
            parts.forEach((val, ci) => {
                const targetCol = cols[startCol + ci];
                if (targetCol) {
                    row[targetCol] = val;
                    if (targetCol === "price_unit") {
                        row.price_manual = true;
                    } else if (targetCol === "pierces") {
                        row.pierces_manual = true;
                    }
                }
            });
        });
        this._recalcLocal();
        this._syncToRecord();
        this._schedulePreview(80);
    }

    onKeydown(index, col, ev) {
        const cols = this.editCols;
        const colIdx = cols.indexOf(col);
        const input = ev.target;

        if (ev.key === "ArrowDown") {
            ev.preventDefault();
            if (index + 1 >= this.state.rows.length) {
                this.state.rows.push(emptyRow(this._nextUid++));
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
                if (colIdx + 1 < cols.length) {
                    this.focusCell(index, cols[colIdx + 1]);
                } else if (index + 1 < this.state.rows.length) {
                    this.focusCell(index + 1, cols[0]);
                }
            }
        } else if (ev.key === "ArrowLeft") {
            if (input.selectionStart === 0 && input.selectionEnd === 0) {
                ev.preventDefault();
                if (colIdx > 0) {
                    this.focusCell(index, cols[colIdx - 1]);
                } else if (index > 0) {
                    this.focusCell(index - 1, cols[cols.length - 1]);
                }
            }
        } else if (ev.key === "Enter") {
            ev.preventDefault();
            if (index + 1 >= this.state.rows.length) {
                this.state.rows.push(emptyRow(this._nextUid++));
            }
            this.focusCell(index + 1, "width");
        } else if (ev.key === "Tab" && !ev.shiftKey && colIdx === cols.length - 1) {
            if (index + 1 >= this.state.rows.length) {
                ev.preventDefault();
                this.state.rows.push(emptyRow(this._nextUid++));
                this.focusCell(index + 1, cols[0]);
            }
        }
    }

    addRow() {
        this.state.rows.push(emptyRow(this._nextUid++));
        this.focusCell(this.state.rows.length - 1, "width");
    }

    removeRow(index) {
        if (this.state.rows.length <= 1) {
            this.state.rows[0] = emptyRow(this._nextUid++);
        } else {
            this.state.rows.splice(index, 1);
        }
        this._syncToRecord();
        this._schedulePreview(80);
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

registry.category("fields").add("pmk_plate_batch_grid", {
    component: PlateBatchGridField,
    supportedTypes: ["text", "char"],
});
