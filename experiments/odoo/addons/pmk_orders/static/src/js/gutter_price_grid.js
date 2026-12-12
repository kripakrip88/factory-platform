/** @odoo-module **/
/**
 * Быстрая таблица прайса и заготовок водосточной системы (2026-12-12).
 *
 *   • мгновенные чипы-фильтры по диаметру (Все / Ø100 / Ø120 / Ø135 / Ø150 / Ø180 / Ø200 / Ø230+)
 *     и по источнику (Все / Своё пр-во / Закупка) — работают без RPC;
 *   • переключение «Своё пр-во» ↔ «Закупка» в 1 клик прямо в строке;
 *   • навигация стрелками ↑↓←→ и Enter по столбцам как в Excel.
 */
import { Component, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const EDIT_COLS = [
    "buy_price_zinc",
    "buy_price_ral",
    "blank_width_mm",
    "blank_length_mm",
    "work_cost",
    "batch_sheet_qty",
];

const DIA_FILTERS = [
    { key: "all", label: "Все" },
    { key: "100", label: "Ø100" },
    { key: "120", label: "Ø120" },
    { key: "135", label: "Ø135" },
    { key: "150", label: "Ø150" },
    { key: "180", label: "Ø180" },
    { key: "200", label: "Ø200" },
    { key: "230+", label: "Ø230+" },
];

const SRC_FILTERS = [
    { key: "all", label: "Все" },
    { key: "make", label: "Своё пр-во" },
    { key: "buy", label: "Закупка" },
];

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

function fmtInput(val) {
    if (val === "" || val === null || val === undefined) {
        return "";
    }
    const n = Number(val);
    if (!Number.isFinite(n) || n === 0) {
        return "";
    }
    return String(n).replace(".", ",");
}

export class GutterPriceGridField extends Component {
    static template = "pmk_orders.GutterPriceGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._lastSentJson = null;

        this.diaFilters = DIA_FILTERS;
        this.srcFilters = SRC_FILTERS;

        const raw = this.props.record.data[this.props.name];
        this.state = useState({
            rows: this._loadFromProp(raw),
            diaFilter: "all",
            srcFilter: "all",
        });

        onWillUpdateProps((nextProps) => {
            const nextRaw = nextProps.record.data[nextProps.name];
            if (nextRaw !== this._lastSentJson && nextRaw !== this.props.record.data[this.props.name]) {
                this.state.rows = this._loadFromProp(nextRaw);
            }
        });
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
                id: Number(r.id || 0),
                item_code: r.item_code || "",
                label: r.label || r.item_code || "",
                diameter: Number(r.diameter || 0),
                default_source: r.default_source === "make" ? "make" : "buy",
                buy_price_zinc: fmtInput(r.buy_price_zinc),
                buy_price_ral: fmtInput(r.buy_price_ral),
                blank_width_mm: fmtInput(r.blank_width_mm),
                blank_length_mm: fmtInput(r.blank_length_mm),
                work_cost: fmtInput(r.work_cost),
                batch_sheet_qty: fmtInput(r.batch_sheet_qty),
            }));
        } catch {
            return [];
        }
    }

    _syncToRecord() {
        const payload = this.state.rows.map((r) => ({
            id: Number(r.id || 0),
            item_code: r.item_code,
            label: r.label,
            diameter: Number(r.diameter || 0),
            default_source: r.default_source === "make" ? "make" : "buy",
            buy_price_zinc: parseNum(r.buy_price_zinc),
            buy_price_ral: parseNum(r.buy_price_ral),
            blank_width_mm: parseNum(r.blank_width_mm),
            blank_length_mm: parseNum(r.blank_length_mm),
            work_cost: parseNum(r.work_cost),
            batch_sheet_qty: Math.round(parseNum(r.batch_sheet_qty)),
        }));
        const json = JSON.stringify(payload);
        this._lastSentJson = json;
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }

    get visibleRows() {
        const df = this.state.diaFilter;
        const sf = this.state.srcFilter;
        return this.state.rows.filter((r) => {
            if (df === "230+") {
                if (r.diameter < 230) return false;
            } else if (df !== "all") {
                if (r.diameter !== Number(df)) return false;
            }
            if (sf !== "all" && r.default_source !== sf) {
                return false;
            }
            return true;
        });
    }

    setDiaFilter(key) {
        this.state.diaFilter = key;
    }

    setSrcFilter(key) {
        this.state.srcFilter = key;
    }

    toggleSource(row) {
        row.default_source = row.default_source === "make" ? "buy" : "make";
        this._syncToRecord();
    }

    onInput(row, col, ev) {
        row[col] = ev.target.value;
        this._syncToRecord();
    }

    onKeydown(visIdx, col, ev) {
        const colIdx = EDIT_COLS.indexOf(col);
        const input = ev.target;
        const total = this.visibleRows.length;

        if (ev.key === "ArrowDown" || ev.key === "Enter") {
            ev.preventDefault();
            if (visIdx + 1 < total) {
                this.focusCell(visIdx + 1, col);
            }
        } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            if (visIdx > 0) {
                this.focusCell(visIdx - 1, col);
            }
        } else if (ev.key === "ArrowRight") {
            if (input.selectionStart === input.value.length && input.selectionEnd === input.value.length) {
                ev.preventDefault();
                if (colIdx + 1 < EDIT_COLS.length) {
                    this.focusCell(visIdx, EDIT_COLS[colIdx + 1]);
                } else if (visIdx + 1 < total) {
                    this.focusCell(visIdx + 1, EDIT_COLS[0]);
                }
            }
        } else if (ev.key === "ArrowLeft") {
            if (input.selectionStart === 0 && input.selectionEnd === 0) {
                ev.preventDefault();
                if (colIdx > 0) {
                    this.focusCell(visIdx, EDIT_COLS[colIdx - 1]);
                } else if (visIdx > 0) {
                    this.focusCell(visIdx - 1, EDIT_COLS[EDIT_COLS.length - 1]);
                }
            }
        }
    }

    focusCell(visIdx, col) {
        setTimeout(() => {
            const el = this.root.el?.querySelector(
                `input[data-row="${visIdx}"][data-col="${col}"]`
            );
            if (el) {
                el.focus();
                el.select();
            }
        }, 0);
    }
}

registry.category("fields").add("pmk_gutter_price_grid", {
    component: GutterPriceGridField,
    supportedTypes: ["text", "char"],
});
