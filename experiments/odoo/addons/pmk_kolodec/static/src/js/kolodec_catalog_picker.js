/** @odoo-module **/
/**
 * Быстрый каталог металлоизделий колодцев (ТПР 901-09-11.84 / 902-09-22.84) в окне подбора в счёт.
 *
 *   • 53 марки по группам (Стремянки С1, Стремянки С, МС-1…МС-8, Скоба МН1, ЗО, К1, Проставки);
 *   • поиск по марке, наименованию, длине; фильтр по группе и «Выбранные (N)»;
 *   • ввод количества 2-м столбцом (как в закладных МН), Enter / ↑ ↓ — переход по строкам;
 *   • автоцена = ceil(металл × (1 + наценка% / 100)), можно править вручную.
 */
import { Component, onMounted, onWillRender, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

function parseNum(v) {
    const n = Number(String(v ?? "").replace(/\s+/g, "").replace(",", "."));
    return Number.isFinite(n) ? n : 0;
}

function m2oId(val) {
    if (!val) {
        return 0;
    }
    return Array.isArray(val) ? (val[0] || 0) : (val.id || val || 0);
}

export class KolodecCatalogPickerField extends Component {
    static template = "pmk_kolodec.KolodecCatalogPicker";
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this._lastSteel = "";
        this._lastMarkup = null;

        this.state = useState({
            loading: true,
            groups: [],
            search: "",
            activeGroup: "all", // "all" | "selected" | group.key
            qtyMap: {},         // key -> string
            priceMap: {},       // key -> string (manual)
        });

        onMounted(async () => {
            const data = this.props.record.data;
            this._lastSteel = data.steel || "Ст3пс";
            this._lastMarkup = parseNum(data.markup_pct);
            await this._loadCatalog();
        });

        onWillRender(() => {
            this._checkHeaderChange(this.props.record.data);
        });

        onWillUpdateProps((nextProps) => {
            this._checkHeaderChange(nextProps.record.data);
        });
    }

    async _loadCatalog() {
        this.state.loading = true;
        try {
            const data = this.props.record.data;
            const res = await this.env.services.orm.call(
                "pmk.kolodec.invoice.wizard",
                "pmk_get_catalog",
                [data.steel || "Ст3пс", m2oId(data.order_id) || false]
            );
            this.state.groups = res?.groups || [];
        } catch {
            // игнорируем при закрытии
        } finally {
            this.state.loading = false;
            this._syncToRecord();
        }
    }

    _checkHeaderChange(data) {
        const steel = data.steel || "Ст3пс";
        const markup = parseNum(data.markup_pct);
        if (this._lastSteel && steel !== this._lastSteel) {
            this._lastSteel = steel;
            this._loadCatalog();
        }
        if (this._lastMarkup !== null && markup !== this._lastMarkup) {
            this._lastMarkup = markup;
            this._syncToRecord();
        }
    }

    get markupPct() {
        return parseNum(this.props.record.data.markup_pct);
    }

    itemPrice(item) {
        const manual = this.state.priceMap[item.key];
        if (manual !== undefined && String(manual).trim() !== "") {
            return parseNum(manual);
        }
        if (item.metal_cost > 0) {
            return Math.ceil(item.metal_cost * (1 + this.markupPct / 100));
        }
        return 0;
    }

    itemPriceDisplay(item) {
        const manual = this.state.priceMap[item.key];
        if (manual !== undefined) {
            return manual;
        }
        const auto = this.itemPrice(item);
        return auto > 0 ? String(auto) : "";
    }

    itemQty(item) {
        return Math.max(0, Math.round(parseNum(this.state.qtyMap[item.key])));
    }

    itemTotal(item) {
        const q = this.itemQty(item);
        return q > 0 ? q * this.itemPrice(item) : 0;
    }

    get selectedCount() {
        let cnt = 0;
        for (const g of this.state.groups) {
            for (const it of g.items) {
                if (this.itemQty(it) > 0) {
                    cnt += 1;
                }
            }
        }
        return cnt;
    }

    get visibleGroups() {
        const q = (this.state.search || "").trim().toLowerCase().replace(/ё/g, "е");
        const active = this.state.activeGroup;
        const out = [];
        for (const g of this.state.groups) {
            if (active !== "all" && active !== "selected" && g.key !== active) {
                continue;
            }
            const items = g.items.filter((it) => {
                if (active === "selected" && this.itemQty(it) <= 0) {
                    return false;
                }
                if (!q) {
                    return true;
                }
                const hay = `${it.designation} ${it.mark} ${it.name} ${it.dims}`.toLowerCase().replace(/ё/g, "е");
                return hay.includes(q);
            });
            if (items.length) {
                out.push({ ...g, items });
            }
        }
        return out;
    }

    get totals() {
        let items = 0;
        let qty = 0;
        let massKg = 0;
        let metalCost = 0;
        let amount = 0;
        for (const g of this.state.groups) {
            for (const it of g.items) {
                const q = this.itemQty(it);
                if (q <= 0) {
                    continue;
                }
                items += 1;
                qty += q;
                massKg += (it.mass_one || 0) * q;
                metalCost += (it.metal_cost || 0) * q;
                amount += q * this.itemPrice(it);
            }
        }
        return { items, qty, massKg, metalCost, amount };
    }

    fmt(val, dec = 0) {
        if (!val) {
            return "";
        }
        return val.toLocaleString("ru-RU", {
            minimumFractionDigits: dec,
            maximumFractionDigits: dec,
        });
    }

    setGroup(key) {
        this.state.activeGroup = key;
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
    }

    onQtyInput(item, ev) {
        this.state.qtyMap[item.key] = ev.target.value;
        this._syncToRecord();
    }

    onPriceInput(item, ev) {
        const val = ev.target.value;
        if (val.trim() === "") {
            delete this.state.priceMap[item.key];
        } else {
            this.state.priceMap[item.key] = val;
        }
        this._syncToRecord();
    }

    onQtyKeydown(ev) {
        if (ev.key !== "Enter" && ev.key !== "ArrowDown" && ev.key !== "ArrowUp") {
            return;
        }
        const inputs = [...(this.root.el?.querySelectorAll("input.pmk-kcp__qty") || [])];
        const idx = inputs.indexOf(ev.target);
        if (idx < 0) {
            return;
        }
        ev.preventDefault();
        const nextIdx = ev.key === "ArrowUp" ? idx - 1 : idx + 1;
        if (nextIdx >= 0 && nextIdx < inputs.length) {
            inputs[nextIdx].focus();
            inputs[nextIdx].select();
        }
    }

    _syncToRecord() {
        const payload = [];
        for (const g of this.state.groups) {
            for (const it of g.items) {
                const q = this.itemQty(it);
                if (q > 0) {
                    payload.push({
                        item_type: it.item_type,
                        mark: it.mark,
                        qty: q,
                        price_unit: this.itemPrice(it),
                    });
                }
            }
        }
        const json = JSON.stringify(payload);
        if (this.props.record.data[this.props.name] !== json) {
            this.props.record.update({ [this.props.name]: json });
        }
    }
}

registry.category("fields").add("pmk_kolodec_catalog_picker", {
    component: KolodecCatalogPickerField,
    supportedTypes: ["text", "char"],
});
