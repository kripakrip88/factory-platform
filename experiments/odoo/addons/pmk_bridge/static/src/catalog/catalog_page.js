/** @odoo-module **/
/**
 * Полноэкранный справочник «Номенклатура» в дизайне «Каталога материалов»:
 *   - сворачиваемые секции дерева категорий слева (Прокат, Лист, Метизы, Изделия, Покрытия и услуги)
 *   - мгновенный поиск и фильтры (Ø / Класс / Покрытие для метизов, Типовые / Индивидуальные для изделий, «только с ценой»)
 *   - раскрывающиеся строки (▸ / ▾) с ценами по форматам/размерам и поставщикам прямо в списке
 *   - сохранение выбранной категории, фильтров и позиции скролла при переходе в карточку и возврате назад
 */
import { Component, onMounted, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const STORAGE_KEY = "pmk_catalog_state_v1";

const MODEL = {
    profile: "pmk.metal.profile",
    sheet: "pmk.metal.sheet",
    fastener: "pmk.metal.fastener",
    products: "product.template",
    other: "product.template",
};

function loadSavedState() {
    try {
        const raw = window.sessionStorage.getItem(STORAGE_KEY);
        return raw ? JSON.parse(raw) : null;
    } catch {
        return null;
    }
}

export class PmkCatalogPage extends Component {
    static template = "pmk_bridge.CatalogPage";
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        const saved = loadSavedState();
        this._savedScroll = saved?.scrollTop || 0;
        this._savedTreeScroll = saved?.treeScrollTop || 0;

        this.state = useState({
            tree: [],
            collapsed: saved?.collapsed || {},
            section: saved?.section || "profile",
            kind: saved?.kind ?? null,
            query: saved?.query || "",
            strength_class: saved?.strength_class || "",
            coating: saved?.coating || "",
            diameter: saved?.diameter || "",
            subtype: saved?.subtype || "",
            priced: Boolean(saved?.priced),
            rows: [],
            more: false,
            loading: false,
            expanded: {},
            details: {},
            detailsLoading: {},
            certs: {},
        });

        onWillStart(async () => {
            const tree = await this.orm.call("pmk.metal.catalog", "catalog_tree", [null, true]);
            this.state.tree = tree;
            if (!saved && tree.length) {
                this.state.section = tree[0].key;
                this.state.kind = null;
            }
            await this.search();
        });

        onMounted(() => {
            if (this._savedScroll || this._savedTreeScroll) {
                requestAnimationFrame(() => {
                    const listEl = document.querySelector(".o_pmk_catalog__list, .o_pmk_catalog__main");
                    if (listEl && this._savedScroll) {
                        listEl.scrollTop = this._savedScroll;
                    }
                    const treeEl = document.querySelector(".o_pmk_catalog__tree");
                    if (treeEl && this._savedTreeScroll) {
                        treeEl.scrollTop = this._savedTreeScroll;
                    }
                });
            }
        });
    }

    _saveState() {
        try {
            const listEl = document.querySelector(".o_pmk_catalog__list, .o_pmk_catalog__main");
            const treeEl = document.querySelector(".o_pmk_catalog__tree");
            const s = this.state;
            window.sessionStorage.setItem(
                STORAGE_KEY,
                JSON.stringify({
                    section: s.section,
                    kind: s.kind,
                    query: s.query,
                    collapsed: { ...s.collapsed },
                    strength_class: s.strength_class,
                    coating: s.coating,
                    diameter: s.diameter,
                    subtype: s.subtype,
                    priced: s.priced,
                    scrollTop: listEl ? listEl.scrollTop : 0,
                    treeScrollTop: treeEl ? treeEl.scrollTop : 0,
                })
            );
        } catch {
            // ignore storage errors
        }
    }

    get isFastener() {
        return this.state.section === "fastener";
    }

    get isProducts() {
        return this.state.section === "products";
    }

    get diameters() {
        const sec = this.state.tree.find((t) => t.key === "fastener");
        const kinds = sec ? sec.kinds.filter((k) => !this.state.kind || k.key === this.state.kind) : [];
        const all = new Set(kinds.flatMap((k) => k.diameters || []));
        return [...all].sort((a, b) => parseFloat(a) - parseFloat(b));
    }

    get classes() {
        if (this.state.kind === "bolt") return ["5.8", "8.8", "10.9"];
        if (this.state.kind === "nut") return ["8", "10", "12"];
        return ["5.8", "8.8", "10.9", "8", "10", "12"];
    }

    sectionTotal(sec) {
        return (sec.kinds || []).reduce((acc, k) => acc + (k.count || 0), 0);
    }

    toggleSection(secKey) {
        this.state.collapsed[secKey] = !this.state.collapsed[secKey];
        this._saveState();
    }

    async search() {
        const s = this.state;
        s.loading = true;
        this._saveState();
        try {
            const res = await this.orm.call("pmk.metal.catalog", "catalog_search", [
                s.section,
                s.kind,
                s.query,
                this.isFastener ? s.strength_class : "",
                this.isFastener ? s.coating : "",
                s.priced,
                this.isFastener ? s.diameter : "",
                true,
                this.isProducts ? s.subtype : "",
            ]);
            s.rows = res.rows || [];
            s.more = Boolean(res.more);
            s.expanded = {};
        } finally {
            s.loading = false;
        }
    }

    selectKind(section, kind) {
        Object.assign(this.state, {
            section,
            kind,
            strength_class: "",
            coating: "",
            diameter: "",
            subtype: "",
        });
        if (section !== "all") {
            this.state.collapsed[section] = false;
        }
        this.search();
    }

    setSubtype(val) {
        this.state.subtype = val;
        this.search();
    }

    onQuery(ev) {
        this.state.query = ev.target.value;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.search(), 250);
    }

    onFilter(field, ev) {
        this.state[field] = ev.target.type === "checkbox" ? ev.target.checked : ev.target.value;
        this.search();
    }

    async toggleExpand(row, ev) {
        if (ev) ev.stopPropagation();
        const key = row.key;
        if (this.state.expanded[key]) {
            this.state.expanded[key] = false;
            return;
        }
        this.state.expanded[key] = true;
        if (this.state.details[key] !== undefined || !row.product_tmpl_id) {
            return;
        }
        this.state.detailsLoading[key] = true;
        try {
            const [items, certs] = await Promise.all([
                this.orm.call("pmk.metal.catalog", "catalog_price_details", [row.product_tmpl_id]),
                this.orm.call("pmk.metal.catalog", "catalog_item_certs", [row.product_tmpl_id]),
            ]);
            this.state.details[key] = items || [];
            this.state.certs[key] = certs || [];
        } finally {
            this.state.detailsLoading[key] = false;
        }
    }

    fmtMoney(val) {
        if (!val) return "";
        return Number(val).toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }

    priceText(row) {
        return this.fmtMoney(row.price);
    }

    tonText(row) {
        if (!row.price_per_ton) return "—";
        return row.price_per_ton.toLocaleString("ru-RU") + " ₽/т";
    }

    dateShort(dateStr) {
        if (!dateStr) return "";
        const m = String(dateStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (!m) return dateStr;
        return `${m[3]}.${m[2]}.${m[1]}`;
    }

    openCert(certId) {
        if (!certId) return;
        this._saveState();
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "pmk.metal.certificate",
            res_id: certId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    openRow(row, ev) {
        if (ev) ev.stopPropagation();
        this._saveState();
        if (row.product_tmpl_id) {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: "product.template",
                res_id: row.product_tmpl_id,
                views: [[false, "form"]],
                target: "current",
            });
            return;
        }
        const [sec, idStr] = String(row.key || "").split(":");
        const model = MODEL[sec];
        const resId = parseInt(idStr, 10);
        if (model && resId) {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: model,
                res_id: resId,
                views: [[false, "form"]],
                target: "current",
            });
        }
    }

    openCertificates() {
        this._saveState();
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "Сертификаты на металл",
            res_model: "pmk.metal.certificate",
            views: [[false, "list"], [false, "form"]],
            context: { search_default_f_ok: 1 },
            target: "current",
        });
    }

    createProduct() {
        this._saveState();
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "Новая позиция",
            res_model: "product.template",
            views: [[false, "form"]],
            target: "current",
        });
    }

    openClassicList() {
        this._saveState();
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "Номенклатура (таблица)",
            res_model: "product.template",
            views: [[false, "list"], [false, "form"]],
            target: "current",
        });
    }
}

registry.category("actions").add("pmk_bridge.catalog_page", PmkCatalogPage);
