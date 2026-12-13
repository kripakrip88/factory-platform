/** @odoo-module **/
/**
 * Всегда открытая быстрая строка ввода позиций в счёте + кнопка «+» (2026-12-13).
 *
 * Возможности:
 *   • Кнопка «+» слева — открывает меню калькуляторов и услуг (на Этапе 2 — большой справочник).
 *   • Поле ввода: поиск по каталогу продаж, создание новой индивидуальной позиции
 *     или ввод шифром (мн 101-1 10шт, бф 1.1 м20 600 8шт, дэ 2500 0,45 8017 10шт,
 *     зонт 500х1000 0,65 8017 2шт) + вставка пачкой Ctrl+V.
 *   • Переходы по Enter: Название → Кол-во → Цена → Enter (добавление за 1 RPC) → Название.
 */
import { Component, onMounted, onWillUnmount, status, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";
import { InvoiceCatalogDialog } from "./invoice_catalog_dialog";

let cachedPickerItems = null;
let inflightPickerLoad = null;

// Прямой запуск стандартных калькуляторов без лишнего RPC action_pmk_add_* (−1 с через VPN)
const DIRECT_WIZARDS = {
    vent: { res_model: "pmk.vent.invoice.wizard", name: "Зонты вентиляционные" },
    dobor: { res_model: "pmk.dobor.invoice.wizard", name: "Доборные элементы" },
    plate: { res_model: "pmk.plate.invoice.wizard", name: "Пластины (лазерная резка)" },
    fence3d: { res_model: "pmk.fence.invoice.wizard", name: "Комплектация 3D-забора" },
    ebk: { res_model: "pmk.ebk.invoice.wizard", name: "Элементы безопасности кровли (ЭБК)" },
    gutter: { res_model: "pmk.gutter.invoice.wizard", name: "Водосточная система" },
    bolt: { res_model: "pmk.bolt.invoice.wizard", name: "Подобрать фундаментный болт" },
    zk: { res_model: "pmk.zk.invoice.wizard", name: "Закладные изделия МН" },
    kolodec: { res_model: "pmk.kolodec.invoice.wizard", name: "Изделия колодцев (ТПР)" },
};

const CIPHER_HINTS = [
    { key: "zk", label: "Шифр · МН", re: /^\s*(?:мн|mh|м1|m1|мс|ms)[\s\-]?\d/i },
    { key: "bolt", label: "Шифр · БФ", re: /^\s*(?:бф|болт\s*(?:фундамент|анкер)?\s*(?:тип\s*)?[125]|[12][.,][12]\s+[мm]\s*-?\s*\d)/i },
    { key: "vent", label: "Шифр · Зонт", re: /^\s*(?:зонт|вз)\b.*\d{2,4}\s*[хx×*]\s*\d{2,4}/i },
    { key: "dobor", label: "Шифр · ДЭ", re: /^\s*(?:дэ|отлив|кон[её]к|планк|парапет|ендов|нащельник)\b.*\d/i },
    { key: "plate", label: "Шифр · Пластина", re: /^\s*(?:пластин\w*|пл|лист)\b.*\d+\s*[хx×*]\s*\d+/i },
    { key: "kolodec", label: "Шифр · Колодец", re: /^\s*(?:тпр|ск[\-\s]?\d|л[\-\s]?\d|сх[\-\s]?\d)/i },
];

function detectCipherHint(text) {
    const src = (text || "").trim();
    if (!src) {
        return null;
    }
    for (const rule of CIPHER_HINTS) {
        if (rule.re.test(src)) {
            return rule;
        }
    }
    return null;
}

function fetchPickerItems(orm, orderId) {
    if (cachedPickerItems) {
        return Promise.resolve(cachedPickerItems);
    }
    if (!inflightPickerLoad) {
        inflightPickerLoad = orm
            .call("sale.order", "pmk_picker_menu", [orderId ? [orderId] : []])
            .then((items) => {
                const list = (items || []).slice();
                list.sort((a, b) => (a.seq ?? 100) - (b.seq ?? 100));
                cachedPickerItems = list;
                inflightPickerLoad = null;
                return cachedPickerItems;
            })
            .catch((err) => {
                inflightPickerLoad = null;
                throw err;
            });
    }
    return inflightPickerLoad;
}

export class InvoicePickerMenu extends Component {
    static template = "pmk_orders.InvoicePickerMenu";
    static props = { ...standardWidgetProps };

    setup() {
        this.nameRef = useRef("nameInput");
        this.qtyRef = useRef("qtyInput");
        this.priceRef = useRef("priceInput");
        this.searchTimer = null;
        this.searchSeq = 0;

        this.state = useState({
            items: cachedPickerItems || [],
            loaded: Boolean(cachedPickerItems),
            text: "",
            selectedTmplId: false,
            qty: "1",
            qtyTouched: false,
            price: "",
            busy: false,
            suggestions: [],
            showSuggestions: false,
            activeIdx: -1,
            cipherHint: null,
        });
        this.load = this.load.bind(this);
        if (!cachedPickerItems) {
            fetchPickerItems(this.env.services.orm, this.props.record.resId)
                .then((items) => {
                    if (status(this) !== "destroyed") {
                        this.state.items = items;
                        this.state.loaded = true;
                    }
                })
                .catch(() => {});
        }

        this._sortWrap = null;
        this._sortOutsideClick = (ev) => {
            if (this._sortWrap && !this._sortWrap.contains(ev.target)) {
                this._sortWrap.classList.remove("is-open");
            }
        };
        onMounted(() => {
            this._mountSortButton();
            document.addEventListener("click", this._sortOutsideClick);
        });
        onWillUnmount(() => {
            document.removeEventListener("click", this._sortOutsideClick);
            if (this._sortWrap) {
                this._sortWrap.remove();
                this._sortWrap = null;
            }
        });
    }

    _mountSortButton() {
        const form = this.nameRef.el?.closest?.(".o_pmk_invoice_form");
        if (!form) {
            return;
        }
        const th = form.querySelector('.o_field_one2many[name="order_line"] th[data-name="product_template_id"]');
        if (!th || th.querySelector(".pmk-line-sort-wrap")) {
            return;
        }
        const wrap = document.createElement("span");
        wrap.className = "pmk-line-sort-wrap";
        wrap.innerHTML = `
            <button type="button" class="pmk-line-sort-btn" title="Сортировать строки счёта">
                <i class="fa fa-sort"></i>
            </button>
            <div class="pmk-line-sort-menu">
                <button type="button" class="pmk-line-sort-opt" data-mode="category">
                    <i class="fa fa-th-large"></i><span>По категориям</span>
                </button>
                <button type="button" class="pmk-line-sort-opt" data-mode="added">
                    <i class="fa fa-clock-o"></i><span>По порядку добавления</span>
                </button>
            </div>
        `;
        const btn = wrap.querySelector(".pmk-line-sort-btn");
        btn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            ev.preventDefault();
            wrap.classList.toggle("is-open");
        });
        for (const opt of wrap.querySelectorAll(".pmk-line-sort-opt")) {
            opt.addEventListener("click", async (ev) => {
                ev.stopPropagation();
                ev.preventDefault();
                wrap.classList.remove("is-open");
                await this.sortLines(opt.dataset.mode);
            });
        }
        const labelSpan = th.querySelector(".d-flex > span, span");
        if (labelSpan) {
            labelSpan.after(wrap);
        } else {
            (th.querySelector(".d-flex") || th).appendChild(wrap);
        }
        this._sortWrap = wrap;
    }

    async sortLines(mode) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const orderId = await this._ensureOrderSaved();
            if (!orderId) {
                return;
            }
            await this.env.services.orm.call("sale.order", "pmk_sort_lines", [[orderId]], { mode });
            await this.props.record.load();
            const msg = mode === "category"
                ? "Строки отсортированы по категориям"
                : "Строки отсортированы по порядку добавления";
            this.env.services.notification.add(msg, { type: "success" });
        } finally {
            if (status(this) !== "destroyed") {
                this.state.busy = false;
            }
        }
    }

    async load() {
        if (cachedPickerItems) {
            this.state.items = cachedPickerItems;
            this.state.loaded = true;
            return;
        }
        const items = await fetchPickerItems(this.env.services.orm, this.props.record.resId);
        if (status(this) !== "destroyed") {
            this.state.items = items;
            this.state.loaded = true;
        }
    }

    async _ensureOrderSaved() {
        const record = this.props.record;
        if (record.isNew || (await record.isDirty())) {
            const saved = await record.save();
            if (!saved) {
                return false;
            }
        }
        return record.resId;
    }

    async openCatalogDialog() {
        const orderId = await this._ensureOrderSaved();
        if (!orderId) {
            return;
        }
        const partner = this.props.record?.data?.partner_id;
        const partnerId = partner?.id || (Array.isArray(partner) ? partner[0] : false);
        const initialLineIds = (this.props.record?.data?.order_line?.records || [])
            .map((r) => r.resId)
            .filter(Boolean);
        this.env.services.dialog.add(InvoiceCatalogDialog, {
            orderId,
            partnerId,
            initialLineIds,
            onAdded: async () => {
                await this.props.record.load();
            },
            onOpenWizard: (wizardKey) => {
                this.run({ key: wizardKey });
            },
        });
    }

    async run(item) {
        const orderId = await this._ensureOrderSaved();
        if (!orderId) {
            return;
        }
        const direct = DIRECT_WIZARDS[item.key];
        let action;
        if (direct) {
            action = {
                type: "ir.actions.act_window",
                name: direct.name,
                res_model: direct.res_model,
                view_mode: "form",
                views: [[false, "form"]],
                target: "new",
                context: { default_order_id: orderId },
            };
        } else {
            action = await this.env.services.orm.call("sale.order", item.method, [[orderId]]);
        }
        if (action) {
            if (action.type === "ir.actions.act_window" && !action.views) {
                action.views = [[false, action.view_mode || "form"]];
            }
            await this.env.services.action.doAction(action, {
                onClose: () => this.props.record.load(),
            });
        } else {
            await this.props.record.load();
        }
    }

    onNameInput(ev) {
        const val = ev.target.value;
        this.state.text = val;
        this.state.selectedTmplId = false;
        this.state.activeIdx = -1;
        const hint = detectCipherHint(val);
        this.state.cipherHint = hint;

        if (this.searchTimer) {
            clearTimeout(this.searchTimer);
            this.searchTimer = null;
        }
        const trimmed = val.trim();
        if (hint || trimmed.length < 2) {
            this.state.suggestions = [];
            this.state.showSuggestions = false;
            return;
        }
        const seq = ++this.searchSeq;
        this.searchTimer = setTimeout(async () => {
            try {
                const partner = this.props.record?.data?.partner_id;
                const partnerId = partner?.id || (Array.isArray(partner) ? partner[0] : false);
                const rows = await this.env.services.orm.call(
                    "sale.order",
                    "pmk_quick_search_products",
                    [],
                    { query: trimmed, partner_id: partnerId, limit: 7 }
                );
                if (status(this) === "destroyed" || seq !== this.searchSeq) {
                    return;
                }
                this.state.suggestions = rows || [];
                this.state.showSuggestions = this.state.suggestions.length > 0;
                this.state.activeIdx = -1;
            } catch (_e) {
                // тихо игнорируем
            }
        }, 160);
    }

    onNameBlur() {
        // Даём клику по пункту выпадашки успеть сработать до скрытия
        setTimeout(() => {
            if (status(this) !== "destroyed") {
                this.state.showSuggestions = false;
            }
        }, 160);
    }

    selectSuggestion(s) {
        this.state.showSuggestions = false;
        this.state.suggestions = [];
        this.state.activeIdx = -1;
        this.submitBatch([
            {
                text: s.name,
                product_tmpl_id: s.id,
                qty: 1,
                qty_explicit: false,
                price: s.list_price || null,
            },
        ]);
    }

    _focusQty() {
        const el = this.qtyRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    _focusPrice() {
        const el = this.priceRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    _focusName() {
        const el = this.nameRef.el;
        if (el) {
            el.focus();
        }
    }

    onNameKeydown(ev) {
        if (this.state.showSuggestions && this.state.suggestions.length) {
            if (ev.key === "ArrowDown") {
                ev.preventDefault();
                this.state.activeIdx = (this.state.activeIdx + 1) % this.state.suggestions.length;
                return;
            }
            if (ev.key === "ArrowUp") {
                ev.preventDefault();
                const len = this.state.suggestions.length;
                this.state.activeIdx = (this.state.activeIdx - 1 + len) % len;
                return;
            }
            if (ev.key === "Escape") {
                ev.preventDefault();
                this.state.showSuggestions = false;
                return;
            }
            if (ev.key === "Enter" && this.state.activeIdx >= 0) {
                ev.preventDefault();
                this.selectSuggestion(this.state.suggestions[this.state.activeIdx]);
                return;
            }
        }
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            if (!this.state.text.trim()) {
                return;
            }
            this.state.showSuggestions = false;
            this.submitCurrent();
        }
    }

    onNamePaste(ev) {
        const text = ev.clipboardData?.getData("text") || "";
        if (!text.includes("\n")) {
            return;
        }
        ev.preventDefault();
        const lines = text
            .replace(/\r/g, "")
            .split("\n")
            .map((line) => line.split("\t").map((c) => c.trim()).filter(Boolean).join(" "))
            .filter(Boolean);
        if (lines.length) {
            this.submitBatch(lines.map((t) => ({ text: t })));
        }
    }

    onQtyInput(ev) {
        this.state.qty = ev.target.value;
        this.state.qtyTouched = true;
    }

    onQtyKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this._focusPrice();
        }
    }

    onPriceInput(ev) {
        this.state.price = ev.target.value;
    }

    onPriceKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.submitCurrent();
        }
    }

    async submitCurrent() {
        const text = (this.state.text || "").trim();
        if (!text || this.state.busy) {
            return;
        }
        await this.submitBatch([
            {
                text,
                product_tmpl_id: this.state.selectedTmplId || false,
                qty: this.state.qty,
                qty_explicit: this.state.qtyTouched,
                price: this.state.price === "" ? null : this.state.price,
            },
        ]);
    }

    async submitBatch(items) {
        if (!items.length || this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.showSuggestions = false;
        try {
            const orderId = await this._ensureOrderSaved();
            if (!orderId) {
                return;
            }
            const res = await this.env.services.orm.call(
                "sale.order",
                "pmk_quick_add_lines",
                [[orderId], items]
            );
            if (status(this) === "destroyed") {
                return;
            }
            this.state.text = "";
            this.state.selectedTmplId = false;
            this.state.qty = "1";
            this.state.qtyTouched = false;
            this.state.price = "";
            this.state.cipherHint = null;
            this.state.suggestions = [];
            await this.props.record.load();
            if (res?.count > 1) {
                this.env.services.notification.add(
                    `Добавлено позиций: ${res.count}`,
                    { type: "success" }
                );
            }
            requestAnimationFrame(() => this._focusName());
        } finally {
            if (status(this) !== "destroyed") {
                this.state.busy = false;
            }
        }
    }
}

registry.category("view_widgets").add("pmk_invoice_picker_menu", {
    component: InvoicePickerMenu,
});
