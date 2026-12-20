/** @odoo-module **/
import { Component, onMounted, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const BOLT_TYPES = ["1.1", "1.2", "2.1", "2.2", "2.3", "3.1", "3.2", "4.1", "4.2", "4.3", "5", "6.1", "6.2", "6.3"];
const BOLT_DIAMS = [12, 16, 20, 24, 30, 36, 42, 48, 56, 64, 72, 80, 90, 100, 110, 125, 140];

function emptyRow(id) {
    return {
        uid: id,
        bolt_type: "1.1",
        diameter: "24",
        length: "",
        qty: "1",
        price_unit: "",
        price_manual: false,
        mass_one: 0,
        mass_total: 0,
        cost_one: 0,
        error: "",
    };
}

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

export class BoltBatchGridField extends Component {
    static template = "pmk_bolt.BoltBatchGrid";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._nextUid = 1;
        this._timer = null;
        this._lastHeaderKey = "";
        this.types = BOLT_TYPES;
        this.diams = BOLT_DIAMS;

        const initial = this._loadFromProp(this.props.record.data[this.props.name]);
        this.state = useState({
            rows: initial.length ? initial : [emptyRow(this._nextUid++), emptyRow(this._nextUid++)],
        });

        onMounted(() => {
            this._lastHeaderKey = this._headerKey(this.props.record.data);
            this._syncToRecord();
            this._schedulePreview(50);
        });

        onWillUpdateProps((nextProps) => {
            const key = this._headerKey(nextProps.record.data);
            if (key !== this._lastHeaderKey) {
                this._lastHeaderKey = key;
                this._schedulePreview(120);
            }
        });
    }

    _headerKey(data) {
        return `${data.steel || "09Г2С"}:${data.nut_kind || "plain"}:${data.markup_pct || 0}`;
    }

    _loadFromProp(raw) {
        if (!raw) return [];
        try {
            const arr = JSON.parse(raw);
            if (!Array.isArray(arr)) return [];
            return arr.map((r) => ({
                uid: this._nextUid++,
                bolt_type: String(r.bolt_type || "1.1"),
                diameter: String(r.diameter || "24"),
                length: r.length ? String(r.length) : "",
                qty: r.qty ? String(r.qty) : "1",
                price_unit: r.price_unit ? String(r.price_unit) : "",
                price_manual: Boolean(r.price_manual),
                mass_one: 0,
                mass_total: 0,
                cost_one: 0,
                error: "",
            }));
        } catch {
            return [];
        }
    }

    _syncToRecord() {
        const payload = this.state.rows.map((r) => ({
            bolt_type: r.bolt_type || "1.1",
            diameter: Math.round(parseNum(r.diameter)),
            length: Math.round(parseNum(r.length)),
            qty: Math.max(1, Math.round(parseNum(r.qty) || 1)),
            price_unit: Math.round(parseNum(r.price_unit)),
            price_manual: Boolean(r.price_manual),
        }));
        const serialized = JSON.stringify(payload);
        if (this.props.record.data[this.props.name] !== serialized) {
            this.props.record.update({ [this.props.name]: serialized });
        }
    }

    _schedulePreview(delay = 220) {
        clearTimeout(this._timer);
        this._timer = setTimeout(() => this._fetchPreview(), delay);
    }

    async _fetchPreview() {
        const orm = this.env.services.orm;
        const d = this.props.record.data;
        const orderId = Array.isArray(d.order_id) ? d.order_id[0] : (d.order_id?.id || d.order_id || false);
        const rows = this.state.rows.map((r) => ({
            bolt_type: r.bolt_type || "1.1",
            diameter: Math.round(parseNum(r.diameter)),
            length: Math.round(parseNum(r.length)),
            qty: Math.max(1, Math.round(parseNum(r.qty) || 1)),
        }));
        try {
            const res = await orm.call("pmk.bolt.invoice.wizard", "pmk_preview_batch", [
                rows,
                d.steel || "09Г2С",
                d.nut_kind || "plain",
                parseNum(d.markup_pct),
                orderId,
            ]);
            let changed = false;
            (res || []).forEach((info, i) => {
                const row = this.state.rows[i];
                if (!row) return;
                row.mass_one = info.mass_one || 0;
                row.mass_total = info.mass_total || 0;
                row.cost_one = info.cost_one || 0;
                row.error = info.error || "";
                if (!row.price_manual && info.price_auto > 0) {
                    const auto = String(Math.round(info.price_auto));
                    if (row.price_unit !== auto) {
                        row.price_unit = auto;
                        changed = true;
                    }
                }
            });
            if (changed) this._syncToRecord();
        } catch {
            // ignore transient RPC errors
        }
    }

    onFieldChange(idx, field, ev) {
        const row = this.state.rows[idx];
        if (!row) return;
        row[field] = ev.target.value;
        if (field === "price_unit") {
            row.price_manual = Boolean(String(ev.target.value || "").trim());
        }
        this._syncToRecord();
        if (field !== "price_unit") {
            this._schedulePreview(180);
        }
    }

    addRow() {
        const last = this.state.rows[this.state.rows.length - 1];
        const nr = emptyRow(this._nextUid++);
        if (last) {
            nr.bolt_type = last.bolt_type;
            nr.diameter = last.diameter;
        }
        this.state.rows.push(nr);
        this._syncToRecord();
    }

    removeRow(idx) {
        if (this.state.rows.length <= 1) {
            this.state.rows[0] = emptyRow(this._nextUid++);
        } else {
            this.state.rows.splice(idx, 1);
        }
        this._syncToRecord();
        this._schedulePreview(100);
    }

    fmtNum(v) {
        return Math.round(Number(v) || 0).toLocaleString("ru-RU");
    }

    get totals() {
        let count = 0;
        let qty = 0;
        let mass = 0;
        let sum = 0;
        for (const r of this.state.rows) {
            if (parseNum(r.length) > 0 && parseNum(r.diameter) > 0) {
                count += 1;
                const q = Math.max(1, Math.round(parseNum(r.qty) || 1));
                qty += q;
                mass += r.mass_total || 0;
                sum += q * Math.round(parseNum(r.price_unit));
            }
        }
        return { count, qty, mass: mass.toFixed(1), sum: Math.round(sum).toLocaleString("ru-RU") };
    }
}

registry.category("fields").add("pmk_bolt_batch_grid", {
    component: BoltBatchGridField,
    supportedTypes: ["text", "char"],
});
