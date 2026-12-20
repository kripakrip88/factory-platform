/** @odoo-module **/
/**
 * Быстрая таблица ввода закладных изделий МН (серии 1.400-15 и 1.400-6/76) в окне подбора (2026-12-11).
 *
 *   • стрелки ↑ ↓ ← →, Tab / Shift+Tab, Enter → на «Марку» следующей строки;
 *   • вставка столбика марок (и кол-ва) прямо из Excel (Ctrl+V);
 *   • разбор марки («мн 201-5 12шт», «мн 104-1 L1200», «м1-9-7»), пластина, анкеры,
 *     масса и себестоимость металла подтягиваются в фоне без потери фокуса;
 *   • коэффициент наценки автоподставляет цену за шт (не затирая ручной ввод).
 */
import { Component, onMounted, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const EDIT_COLS = ["mark", "qty", "price_unit"];

function emptyRow(id) {
    return {
        uid: id,
        mark: "",
        qty: "1",
        qty_manual: false,
        uom: "pcs",
        uom_label: "",
        price_unit: "",
        price_manual: false,
        plate: "",
        anchors: "",
        mass_one: 0,
        metal_cost: 0,
        missing: "",
        error: "",
    };
}

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

export class ZkInvoiceGridField extends Component {
    static template = "pmk_zakladnye.ZkInvoiceGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._timer = null;
        this._lastCoef = "";

        const initial = this._loadFromProp(this.props.record.data[this.props.name]);
        this.state = useState({
            rows: initial.length ? initial : [emptyRow(this._nextUid++), emptyRow(this._nextUid++)],
        });

        onMounted(() => {
            this._lastCoef = String(this.props.record.data.markup_coef || 0);
        this._lastGrade = String(this.props.record.data.steel_grade_id?.[0] || this.props.record.data.steel_grade_id?.id || 0);
        this._lastRebarGrade = String(this.props.record.data.rebar_grade_id?.[0] || this.props.record.data.rebar_grade_id?.id || 0);
            this._syncToRecord();
            this._schedulePreview(50);
            setTimeout(() => this.focusCell(0, "mark"), 40);
        });

        onWillUpdateProps((nextProps) => {
            const coefKey = String(nextProps.record.data.markup_coef || 0);
            if (coefKey !== this._lastCoef) {
                this._lastCoef = coefKey;
                this._applyCoefPrices(nextProps.record.data.markup_coef);
            }
            const gVal = nextProps.record.data.steel_grade_id;
            const gradeKey = String(Array.isArray(gVal) ? gVal[0] : (gVal?.id || gVal || 0));
            const rgVal = nextProps.record.data.rebar_grade_id;
            const rGradeKey = String(Array.isArray(rgVal) ? rgVal[0] : (rgVal?.id || rgVal || 0));
            if (gradeKey !== this._lastGrade || rGradeKey !== this._lastRebarGrade) {
                this._lastGrade = gradeKey;
                this._lastRebarGrade = rGradeKey;
                this._fetchPreview();
            }
        });
    }

    _applyCoefPrices(rawCoef) {
        const coef = parseNum(rawCoef ?? this.props.record.data.markup_coef);
        if (coef <= 0) {
            return;
        }
        let changed = false;
        for (const r of this.state.rows) {
            if (!r.price_manual && r.metal_cost > 0) {
                const auto = String(Math.ceil(r.metal_cost * coef));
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
                uid: this._nextUid++,
                mark: r.mark || "",
                qty: r.qty ? String(r.qty) : "1",
                qty_manual: Boolean(r.qty),
                price_unit: r.price_unit ? String(r.price_unit) : "",
                price_manual: Boolean(r.price_unit),
                plate: r.plate || "",
                anchors: r.anchors || "",
                mass_one: r.mass_one || 0,
                metal_cost: r.metal_cost || 0,
                missing: r.missing || "",
                error: r.error || "",
            }));
        } catch {
            return [];
        }
    }

    _syncToRecord() {
        const payload = this.state.rows
            .map((r) => ({
                mark: String(r.mark || "").trim(),
                qty: Math.max(0.01, parseNum(r.qty) || 1),
                price_unit: parseNum(r.price_unit),
            }))
            .filter((r) => r.mark.length > 0);
        const json = JSON.stringify(payload);
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }

    _schedulePreview(delay = 280) {
        if (this._timer) {
            clearTimeout(this._timer);
        }
        this._timer = setTimeout(() => this._fetchPreview(), delay);
    }

    async _fetchPreview() {
        const data = this.props.record.data;
        const orderId = Array.isArray(data.order_id) ? data.order_id[0] : (data.order_id?.id || data.order_id || false);
        const gradeId = Array.isArray(data.steel_grade_id) ? data.steel_grade_id[0] : (data.steel_grade_id?.id || data.steel_grade_id || false);
        const rebarGradeId = Array.isArray(data.rebar_grade_id) ? data.rebar_grade_id[0] : (data.rebar_grade_id?.id || data.rebar_grade_id || false);

        const req = this.state.rows.map((r) => ({
            uid: r.uid,
            mark: String(r.mark || "").trim(),
        }));
        if (!req.some((r) => r.mark.length > 0)) {
            return;
        }
        try {
            const res = await this.env.services.orm.call(
                "pmk.zk.invoice.wizard",
                "pmk_preview_batch",
                [req, orderId, gradeId, rebarGradeId]
            );
            const byUid = new Map((res || []).map((item) => [item.uid, item]));
            let qtyChanged = false;
            for (const r of this.state.rows) {
                const info = byUid.get(r.uid);
                if (info) {
                    r.plate = info.plate || "";
                    r.anchors = info.anchors || "";
                    r.mass_one = info.mass_one || 0;
                    r.metal_cost = info.metal_cost || 0;
                    r.uom = info.uom || "pcs";
                    r.uom_label = info.uom_label || "";
                    r.missing = info.missing || "";
                    r.error = info.error || "";
                    if (info.parsed_qty > 0 && !r.qty_manual) {
                        r.qty = String(info.parsed_qty);
                        qtyChanged = true;
                    }
                }
            }
            if (qtyChanged) {
                this._syncToRecord();
            }
            this._applyCoefPrices();
        } catch {
            // тихо игнорируем при быстром закрытии окна
        }
    }

    rowTotal(r) {
        const qty = Math.max(0, parseNum(r.qty) || 0);
        const price = parseNum(r.price_unit);
        return qty * price;
    }

    get totals() {
        let count = 0;
        let massKg = 0;
        let metalCost = 0;
        let amount = 0;
        for (const r of this.state.rows) {
            if (!String(r.mark || "").trim() || r.error) {
                continue;
            }
            const q = Math.max(0.01, parseNum(r.qty) || 1);
            count += 1;
            massKg += (r.mass_one || 0) * q;
            metalCost += (r.metal_cost || 0) * q;
            amount += this.rowTotal(r);
        }
        return { count, massKg, metalCost, amount };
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
        } else if (col === "qty") {
            r.qty_manual = ev.target.value.trim() !== "";
        } else if (col === "mark") {
            r.qty_manual = false;
            if (!r.mark.trim()) {
                r.plate = "";
                r.anchors = "";
                r.mass_one = 0;
                r.metal_cost = 0;
                r.uom = "pcs";
                r.uom_label = "";
                r.missing = "";
                r.error = "";
            }
            this._schedulePreview(260);
        }
        this._syncToRecord();
    }

    onPaste(index, col, ev) {
        const text = ev.clipboardData?.getData("text/plain") || "";
        if (!text.includes("\n") && !text.includes("\t")) {
            return;
        }
        ev.preventDefault();
        const lines = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const startCol = EDIT_COLS.indexOf(col);
        lines.forEach((line, offset) => {
            const parts = line.split(/\t/).map((s) => s.trim()).filter(Boolean);
            const idx = index + offset;
            while (this.state.rows.length <= idx) {
                this.state.rows.push(emptyRow(this._nextUid++));
            }
            parts.forEach((val, ci) => {
                const targetCol = EDIT_COLS[startCol + ci];
                if (targetCol) {
                    this.state.rows[idx][targetCol] = val;
                    if (targetCol === "qty") {
                        this.state.rows[idx].qty_manual = true;
                    }
                    if (targetCol === "price_unit") {
                        this.state.rows[idx].price_manual = true;
                    }
                }
            });
        });
        this._syncToRecord();
        this._schedulePreview(100);
    }

    onKeydown(index, col, ev) {
        const colIdx = EDIT_COLS.indexOf(col);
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
                if (colIdx + 1 < EDIT_COLS.length) {
                    this.focusCell(index, EDIT_COLS[colIdx + 1]);
                } else if (index + 1 < this.state.rows.length) {
                    this.focusCell(index + 1, EDIT_COLS[0]);
                }
            }
        } else if (ev.key === "ArrowLeft") {
            if (input.selectionStart === 0 && input.selectionEnd === 0) {
                ev.preventDefault();
                if (colIdx > 0) {
                    this.focusCell(index, EDIT_COLS[colIdx - 1]);
                } else if (index > 0) {
                    this.focusCell(index - 1, EDIT_COLS[EDIT_COLS.length - 1]);
                }
            }
        } else if (ev.key === "Enter") {
            ev.preventDefault();
            if (index + 1 >= this.state.rows.length) {
                this.state.rows.push(emptyRow(this._nextUid++));
            }
            this.focusCell(index + 1, "mark");
        } else if (ev.key === "Tab" && !ev.shiftKey && colIdx === EDIT_COLS.length - 1) {
            if (index + 1 >= this.state.rows.length) {
                ev.preventDefault();
                this.state.rows.push(emptyRow(this._nextUid++));
                this.focusCell(index + 1, EDIT_COLS[0]);
            }
        }
    }

    addRow() {
        this.state.rows.push(emptyRow(this._nextUid++));
        this.focusCell(this.state.rows.length - 1, "mark");
    }

    removeRow(index) {
        if (this.state.rows.length <= 1) {
            this.state.rows[0] = emptyRow(this._nextUid++);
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

registry.category("fields").add("pmk_zk_invoice_grid", {
    component: ZkInvoiceGridField,
    supportedTypes: ["text", "char"],
});
