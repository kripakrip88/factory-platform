/** @odoo-module **/
/**
 * Каталог закладных изделий МН по номерам (серии 1.400-15 и 1.400-6/76) (2026-12-11).
 *
 *   • Группы по номерам (МН 101, МН 102, МН 104 (пог. м), МН 201… + М0..М9) в аккордеоне;
 *   • Мгновенный поиск (понимает латиницу «mh 201»), фильтр по серии и «Выбранные (N)»;
 *   • При раскрытии группы в фоне подтягивает себестоимость металла из прайсов;
 *   • Вписываете количество прямо напротив нужных марок → «Добавить в счёт» разом.
 */
import { Component, onMounted, onWillUpdateProps, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

let _cachedGroups = null;

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

function normSearch(s) {
    return String(s || "")
        .toLowerCase()
        .replace(/m/g, "м")
        .replace(/h/g, "н")
        .replace(/c/g, "с")
        .replace(/ё/g, "е")
        .replace(/\s+/g, " ")
        .trim();
}

export class ZkCatalogPickerField extends Component {
    static template = "pmk_zakladnye.ZkCatalogPicker";
    static props = { ...standardFieldProps };

    setup() {
        this._lastCoef = "";
        this._loadedCostMarks = new Set();
        this.state = useState({
            loading: !_cachedGroups,
            groups: _cachedGroups || [],
            search: "",
            series: "15",
            onlySelected: false,
            expanded: {},
            // mark -> { qty: string, price_unit: string, price_manual: bool }
            picked: {},
            // mark -> { metal_cost: number, mass_one: number, missing: string }
            costs: {},
        });

        onMounted(async () => {
            this._lastCoef = String(this.props.record.data.markup_coef || 0);
        this._lastGrade = String(this.props.record.data.steel_grade_id?.[0] || this.props.record.data.steel_grade_id?.id || 0);
        this._lastRebarGrade = String(this.props.record.data.rebar_grade_id?.[0] || this.props.record.data.rebar_grade_id?.id || 0);
            this._loadFromProp(this.props.record.data[this.props.name]);
            if (!_cachedGroups) {
                try {
                    const groups = await this.env.services.orm.call(
                        "pmk.zk.invoice.wizard",
                        "pmk_catalog_groups",
                        []
                    );
                    _cachedGroups = groups || [];
                    this.state.groups = _cachedGroups;
                } finally {
                    this.state.loading = false;
                }
            }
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
                this._loadedCostMarks.clear();
                const openGroup = (this.state.groups || []).find((g) => g.code === this.state.openCode);
                if (openGroup) {
                    this._fetchGroupCosts(openGroup.items);
                }
            }
        });
    }

    _loadFromProp(raw) {
        if (!raw) {
            return;
        }
        try {
            const arr = JSON.parse(raw);
            if (!Array.isArray(arr)) {
                return;
            }
            for (const r of arr) {
                if (r.mark && parseNum(r.qty) > 0) {
                    this.state.picked[r.mark] = {
                        qty: String(r.qty),
                        price_unit: r.price_unit ? String(r.price_unit) : "",
                        price_manual: Boolean(r.price_unit),
                    };
                }
            }
        } catch {
            // ignore
        }
    }

    _syncToRecord() {
        const payload = [];
        for (const [mark, entry] of Object.entries(this.state.picked)) {
            const qty = parseNum(entry.qty);
            if (qty > 0) {
                payload.push({
                    mark,
                    qty,
                    price_unit: parseNum(entry.price_unit),
                });
            }
        }
        const json = JSON.stringify(payload);
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }

    _applyCoefPrices(rawCoef) {
        const coef = parseNum(rawCoef ?? this.props.record.data.markup_coef);
        if (coef <= 0) {
            return;
        }
        let changed = false;
        for (const [mark, entry] of Object.entries(this.state.picked)) {
            const cost = this.state.costs[mark]?.metal_cost || 0;
            if (!entry.price_manual && cost > 0) {
                const auto = String(Math.ceil(cost * coef));
                if (entry.price_unit !== auto) {
                    entry.price_unit = auto;
                    changed = true;
                }
            }
        }
        if (changed) {
            this._syncToRecord();
        }
    }

    async _fetchGroupCosts(items) {
        const todo = (items || []).filter((it) => !this._loadedCostMarks.has(it.mark));
        if (!todo.length) {
            return;
        }
        for (const it of todo) {
            this._loadedCostMarks.add(it.mark);
        }
        const data = this.props.record.data;
        const orderId = Array.isArray(data.order_id) ? data.order_id[0] : (data.order_id?.id || data.order_id || false);
        const gradeId = Array.isArray(data.steel_grade_id) ? data.steel_grade_id[0] : (data.steel_grade_id?.id || data.steel_grade_id || false);
        const rebarGradeId = Array.isArray(data.rebar_grade_id) ? data.rebar_grade_id[0] : (data.rebar_grade_id?.id || data.rebar_grade_id || false);
        const req = todo.map((it) => ({ uid: it.mark, mark: it.mark }));
        try {
            const res = await this.env.services.orm.call(
                "pmk.zk.invoice.wizard",
                "pmk_preview_batch",
                [req, orderId, gradeId, rebarGradeId]
            );
            const coef = parseNum(this.props.record.data.markup_coef);
            let changed = false;
            for (const info of res || []) {
                this.state.costs[info.uid] = {
                    metal_cost: info.metal_cost || 0,
                    mass_one: info.mass_one || 0,
                    missing: info.missing || "",
                };
                const entry = this.state.picked[info.uid];
                if (entry && !entry.price_manual && coef > 0 && info.metal_cost > 0) {
                    entry.price_unit = String(Math.ceil(info.metal_cost * coef));
                    changed = true;
                }
            }
            if (changed) {
                this._syncToRecord();
            }
        } catch {
            // тихо игнорируем при закрытии
        }
    }

    toggleGroup(group) {
        const next = !this.state.expanded[group.id];
        this.state.expanded[group.id] = next;
        if (next) {
            this._fetchGroupCosts(group.items);
        }
    }

    isExpanded(group) {
        if (this.state.onlySelected) {
            return true;
        }
        if (normSearch(this.state.search).length >= 2) {
            return true;
        }
        return Boolean(this.state.expanded[group.id]);
    }

    groupPickedCount(group) {
        let n = 0;
        for (const it of group.items) {
            if (parseNum(this.state.picked[it.mark]?.qty) > 0) {
                n += 1;
            }
        }
        return n;
    }

    get visibleGroups() {
        const q = normSearch(this.state.search);
        const qCompact = q.replace(/\s+/g, "");
        const series = this.state.series;
        const onlySel = this.state.onlySelected;
        const out = [];
        for (const g of this.state.groups) {
            if (series !== "all" && g.series !== series) {
                continue;
            }
            let items = g.items;
            if (onlySel) {
                items = items.filter((it) => parseNum(this.state.picked[it.mark]?.qty) > 0);
            }
            if (q) {
                const gNorm = normSearch(g.name);
                const gMatch = gNorm.includes(q) || gNorm.replace(/\s+/g, "").includes(qCompact);
                if (!gMatch) {
                    items = items.filter((it) => {
                        const m = normSearch(it.mark);
                        return m.includes(q) || m.replace(/\s+/g, "").includes(qCompact);
                    });
                }
            }
            if (items.length) {
                out.push({ ...g, items });
            }
        }
        return out;
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        if (normSearch(this.state.search).length >= 2) {
            const vis = this.visibleGroups;
            if (vis.length <= 5) {
                for (const g of vis) {
                    this._fetchGroupCosts(g.items);
                }
            }
        }
    }

    setSeries(code) {
        this.state.series = code;
    }

    toggleOnlySelected() {
        this.state.onlySelected = !this.state.onlySelected;
    }

    onQtyInput(item, ev) {
        const raw = ev.target.value;
        const val = parseNum(raw);
        if (!this.state.picked[item.mark]) {
            this.state.picked[item.mark] = { qty: "", price_unit: "", price_manual: false };
        }
        const entry = this.state.picked[item.mark];
        entry.qty = raw;
        if (val > 0) {
            const coef = parseNum(this.props.record.data.markup_coef);
            const cost = this.state.costs[item.mark]?.metal_cost || 0;
            if (!entry.price_manual && coef > 0 && cost > 0) {
                entry.price_unit = String(Math.ceil(cost * coef));
            } else if (!this._loadedCostMarks.has(item.mark)) {
                this._fetchGroupCosts([item]);
            }
        }
        this._syncToRecord();
    }

    onPriceInput(item, ev) {
        const raw = ev.target.value;
        if (!this.state.picked[item.mark]) {
            this.state.picked[item.mark] = { qty: "", price_unit: "", price_manual: false };
        }
        this.state.picked[item.mark].price_unit = raw;
        this.state.picked[item.mark].price_manual = raw.trim() !== "";
        this._syncToRecord();
    }

    clearSelection() {
        for (const k of Object.keys(this.state.picked)) {
            delete this.state.picked[k];
        }
        this.state.onlySelected = false;
        this._syncToRecord();
    }

    itemQty(mark) {
        return this.state.picked[mark]?.qty || "";
    }

    itemPrice(mark) {
        const entry = this.state.picked[mark];
        if (entry && entry.price_unit !== "") {
            return entry.price_unit;
        }
        const coef = parseNum(this.props.record.data.markup_coef);
        const cost = this.state.costs[mark]?.metal_cost || 0;
        if (coef > 0 && cost > 0) {
            return String(Math.ceil(cost * coef));
        }
        return "";
    }

    itemCost(mark) {
        return this.state.costs[mark]?.metal_cost || 0;
    }

    itemMass(item) {
        return this.state.costs[item.mark]?.mass_one || item.mass || 0;
    }

    get totals() {
        let count = 0;
        let massKg = 0;
        let metalCost = 0;
        let amount = 0;
        for (const g of this.state.groups) {
            for (const it of g.items) {
                const entry = this.state.picked[it.mark];
                const q = parseNum(entry?.qty);
                if (q <= 0) {
                    continue;
                }
                count += 1;
                const m = this.state.costs[it.mark]?.mass_one || it.mass || 0;
                const c = this.state.costs[it.mark]?.metal_cost || 0;
                const p = parseNum(entry?.price_unit);
                massKg += m * q;
                metalCost += c * q;
                amount += p * q;
            }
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
}

registry.category("fields").add("pmk_zk_catalog_picker", {
    component: ZkCatalogPickerField,
    supportedTypes: ["text", "char"],
});
