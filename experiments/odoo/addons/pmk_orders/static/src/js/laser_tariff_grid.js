/** @odoo-module **/
/**
 * Быстрая таблица ввода тарифов лазерной резки по толщинам (как в калькуляторе Бутика).
 *
 *   • стрелки ↑ ↓ ← →, Tab / Shift+Tab, Enter → вниз (на последней строке добавляет новую);
 *   • вставка из Excel (Ctrl+V: Толщина \t Рез \t Пробивка \t Примечание);
 *   • мгновенная синхронизация с полем lines_json (сохраняется в line_ids штатным сейвом формы).
 */
import { Component, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const EDIT_COLS = ["thickness_mm", "price_per_m", "price_per_pierce", "note"];

function emptyRow(uid) {
    return {
        uid,
        id: 0,
        thickness_mm: "",
        price_per_m: "",
        price_per_pierce: "",
        note: "",
    };
}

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

export class LaserTariffGridField extends Component {
    static template = "pmk_orders.LaserTariffGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._lastSentJson = null;

        const raw = this.props.record.data[this.props.name];
        const initial = this._loadFromProp(raw);
        this.state = useState({
            rows: initial.length ? initial : [emptyRow(this._nextUid++)],
        });

        onWillUpdateProps((nextProps) => {
            const nextRaw = nextProps.record.data[nextProps.name];
            if (nextRaw !== this._lastSentJson && nextRaw !== this.props.record.data[this.props.name]) {
                const loaded = this._loadFromProp(nextRaw);
                this.state.rows = loaded.length ? loaded : [emptyRow(this._nextUid++)];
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
                thickness_mm: fmtInput(r.thickness_mm),
                price_per_m: fmtInput(r.price_per_m),
                price_per_pierce: fmtInput(r.price_per_pierce),
                note: r.note || "",
            }));
        } catch {
            return [];
        }
    }

    _syncToRecord() {
        const payload = this.state.rows
            .map((r) => ({
                id: Number(r.id || 0),
                thickness_mm: parseNum(r.thickness_mm),
                price_per_m: parseNum(r.price_per_m),
                price_per_pierce: parseNum(r.price_per_pierce),
                note: String(r.note || "").trim(),
            }))
            .filter((r) => r.thickness_mm > 0);
        const json = JSON.stringify(payload);
        this._lastSentJson = json;
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }

    get filledCount() {
        return this.state.rows.filter((r) => parseNum(r.thickness_mm) > 0).length;
    }

    onInput(index, col, ev) {
        this.state.rows[index][col] = ev.target.value;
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
            const parts = line.split("\t").map((s) => s.trim());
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
        this._syncToRecord();
    }

    onKeydown(index, col, ev) {
        const colIdx = EDIT_COLS.indexOf(col);
        const input = ev.target;

        if (ev.key === "ArrowDown" || ev.key === "Enter") {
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
        this.focusCell(this.state.rows.length - 1, "thickness_mm");
    }

    removeRow(index) {
        if (this.state.rows.length <= 1) {
            this.state.rows[0] = emptyRow(this._nextUid++);
        } else {
            this.state.rows.splice(index, 1);
        }
        this._syncToRecord();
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

registry.category("fields").add("pmk_laser_tariff_grid", {
    component: LaserTariffGridField,
    supportedTypes: ["text", "char"],
});
