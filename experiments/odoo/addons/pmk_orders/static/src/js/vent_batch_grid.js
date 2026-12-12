/** @odoo-module **/
/**
 * Быстрая таблица ввода размеров зонтов вентиляционных в окне подбора (2026-12-11).
 *
 * Работает как сетка Бутика / Excel — без тупежа штатного one2many Odoo:
 *   • стрелки ↑ ↓ ← →, Tab / Shift+Tab, Enter (на последней строке сам добавляет новую);
 *   • вставка нескольких строк из Excel (Ctrl+V);
 *   • габарит зонта и суммы считаются за 0 мс в браузере;
 *   • лист 1250, масса и себестоимость металла подтягиваются в фоне без потери фокуса.
 */
import { Component, onMounted, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const EDIT_COLS = ["width", "length", "qty", "price_unit"];

function emptyRow(id) {
    return {
        uid: id,
        width: "",
        length: "",
        qty: "1",
        price_unit: "",
        price_manual: false,
        hood_size: "",
        sheet_1250_m: 0,
        mass_net_kg: 0,
        metal_cost: 0,
        error: "",
    };
}

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

export class VentBatchGridField extends Component {
    static template = "pmk_orders.VentBatchGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._timer = null;
        this._lastHeaderKey = "";

        const initial = this._loadFromProp(this.props.record.data[this.props.name]);
        this.state = useState({
            rows: initial.length ? initial : [emptyRow(this._nextUid++), emptyRow(this._nextUid++)],
        });

        onMounted(() => {
            this._lastHeaderKey = this._headerKey(this.props.record.data);
            this._syncToRecord();
            this._schedulePreview(50);
            setTimeout(() => this.focusCell(0, "width"), 40);
        });

        onWillUpdateProps((nextProps) => {
            const key = this._headerKey(nextProps.record.data);
            if (key !== this._lastHeaderKey) {
                this._lastHeaderKey = key;
                this._recalcLocal();
                this._applyCoefPrices(nextProps.record.data.markup_coef);
                this._schedulePreview(150);
            }
        });
    }

    _headerKey(data) {
        const sheet = Array.isArray(data.sheet_id) ? data.sheet_id[0] : (data.sheet_id?.id || data.sheet_id || 0);
        const coat = Array.isArray(data.coating_id) ? data.coating_id[0] : (data.coating_id?.id || data.coating_id || 0);
        return `${sheet}:${coat}:${data.sves || 150}:${data.markup_coef || 0}`;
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
                width: r.width ? String(r.width) : "",
                length: r.length ? String(r.length) : "",
                qty: r.qty ? String(r.qty) : "1",
                price_unit: r.price_unit ? String(r.price_unit) : "",
                hood_size: r.hood_size || "",
                sheet_1250_m: r.sheet_1250_m || 0,
                mass_net_kg: r.mass_net_kg || 0,
                metal_cost: r.metal_cost || 0,
                error: r.error || "",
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
        const sves = Math.round(parseNum(this.props.record.data.sves) || 150);
        for (const r of this.state.rows) {
            const w = Math.round(parseNum(r.width));
            const l = Math.round(parseNum(r.length));
            if (w > 0 && l > 0) {
                const a = Math.min(w, l);
                const b = Math.max(w, l);
                r.hood_size = `${b + 2 * sves} × ${a + 2 * sves}`;
            } else {
                r.hood_size = "";
                r.sheet_1250_m = 0;
                r.mass_net_kg = 0;
                r.metal_cost = 0;
                r.error = "";
            }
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
        const sheetId = Array.isArray(data.sheet_id) ? data.sheet_id[0] : (data.sheet_id?.id || data.sheet_id || false);
        const coatingId = Array.isArray(data.coating_id) ? data.coating_id[0] : (data.coating_id?.id || data.coating_id || false);
        const orderId = Array.isArray(data.order_id) ? data.order_id[0] : (data.order_id?.id || data.order_id || false);
        const sves = Math.round(parseNum(data.sves) || 150);

        const req = this.state.rows.map((r) => ({
            uid: r.uid,
            width: Math.round(parseNum(r.width)),
            length: Math.round(parseNum(r.length)),
        }));
        if (!req.some((r) => r.width > 0 && r.length > 0)) {
            return;
        }
        try {
            const res = await this.env.services.orm.call(
                "pmk.vent.invoice.wizard",
                "pmk_preview_batch",
                [req, sheetId, coatingId, sves, orderId]
            );
            const byUid = new Map((res || []).map((item) => [item.uid, item]));
            for (const r of this.state.rows) {
                const info = byUid.get(r.uid);
                if (info) {
                    r.hood_size = info.hood_size || r.hood_size;
                    r.sheet_1250_m = info.sheet_1250_m || 0;
                    r.mass_net_kg = info.mass_net_kg || 0;
                    r.metal_cost = info.metal_cost || 0;
                    r.error = info.error || "";
                }
            }
            this._applyCoefPrices();
        } catch {
            // тихо игнорируем при быстром закрытии окна
        }
    }

    rowTotal(r) {
        const qty = Math.max(0, Math.round(parseNum(r.qty) || 0));
        const price = parseNum(r.price_unit);
        return qty * price;
    }

    get totals() {
        let qty = 0;
        let sheetM = 0;
        let massKg = 0;
        let metalCost = 0;
        let amount = 0;
        for (const r of this.state.rows) {
            const w = Math.round(parseNum(r.width));
            const l = Math.round(parseNum(r.length));
            if (w <= 0 || l <= 0 || r.error) {
                continue;
            }
            const q = Math.max(1, Math.round(parseNum(r.qty) || 1));
            qty += q;
            sheetM += (r.sheet_1250_m || 0) * q;
            massKg += (r.mass_net_kg || 0) * q;
            metalCost += (r.metal_cost || 0) * q;
            amount += this.rowTotal(r);
        }
        return { qty, sheetM, massKg, metalCost, amount };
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
        this.state.rows[index][col] = ev.target.value;
        if (col === "price_unit") {
            this.state.rows[index].price_manual = ev.target.value.trim() !== "";
        }
        if (col === "width" || col === "length") {
            this._recalcLocal();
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
            const parts = line.split(/\t|[xх×*]/i).map((s) => s.trim()).filter(Boolean);
            const idx = index + offset;
            while (this.state.rows.length <= idx) {
                this.state.rows.push(emptyRow(this._nextUid++));
            }
            parts.forEach((val, ci) => {
                const targetCol = EDIT_COLS[startCol + ci];
                if (targetCol) {
                    this.state.rows[idx][targetCol] = val;
                }
            });
        });
        this._recalcLocal();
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
            this.focusCell(index + 1, "width");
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
        this.focusCell(this.state.rows.length - 1, "width");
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

registry.category("fields").add("pmk_vent_batch_grid", {
    component: VentBatchGridField,
    supportedTypes: ["text", "char"],
});
