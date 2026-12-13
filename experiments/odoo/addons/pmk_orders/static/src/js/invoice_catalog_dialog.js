/** @odoo-module **/
/**
 * Единый справочник изделий и полных калькуляторов по кнопке «+» (2026-12-13).
 *
 * • Слева — вертикальное меню всех категорий (9 полных калькуляторов + Услуги + Каталог).
 * • Справа — встроенный полный калькулятор (<View type="form"/>) с закреплённой внизу
 *   кнопкой «Добавить в счёт» (не нужно листать длинные таблицы вниз).
 * • Снизу — живой список добавленных за сеанс позиций из всех категорий: можно сразу
 *   поправить количество, цену или удалить строку ×, а в конце нажать «Готово»
 *   (или «Отменить добавленное»).
 */
import { Component, onMounted, status, useChildSubEnv, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { View } from "@web/views/view";

const CATEGORIES = [
    { key: "zk", label: "Закладные МН", resModel: "pmk.zk.invoice.wizard" },
    { key: "bolt", label: "Фундаментные болты", resModel: "pmk.bolt.invoice.wizard" },
    { key: "vent", label: "Вентзонты", resModel: "pmk.vent.invoice.wizard" },
    { key: "dobor", label: "Доборные элементы", resModel: "pmk.dobor.invoice.wizard" },
    { key: "gutter", label: "Водосточная система", resModel: "pmk.gutter.invoice.wizard" },
    { key: "ebk", label: "Безопасность кровли", resModel: "pmk.ebk.invoice.wizard" },
    { key: "fence3d", label: "Заборы 3D", resModel: "pmk.fence.invoice.wizard" },
    { key: "plate", label: "Пластины (лазер)", resModel: "pmk.plate.invoice.wizard" },
    { key: "kolodec", label: "Колодцы (ТПР)", resModel: "pmk.kolodec.invoice.wizard" },
    { key: "service", label: "Услуги", resModel: null },
    { key: "catalog", label: "Каталог и номенклатура", resModel: null },
];

const SERVICE_PRESETS = [
    "Доставка по городу",
    "Доставка на объект",
    "Монтажные работы",
    "Погрузо-разгрузочные работы",
    "Полимерная покраска",
    "Горячее цинкование",
];

let _embedPortalSeq = 1;

/**
 * Обёртка для встроенного полного калькулятора (<View type="form"/>):
 * • порталит footer калькулятора в sticky-панель .pmk-cat-embed-footer;
 * • перехватывает doActionButton / doAction, чтобы после клика «Добавить в счёт»
 *   окно справочника не закрывалось, а сразу обновляло нижний список позиций.
 */
class EmbeddedWizardPane extends Component {
    static template = "pmk_orders.EmbeddedWizardPane";
    static components = { View };
    static props = {
        resModel: String,
        orderId: Number,
        onAdded: Function,
    };

    setup() {
        this.portalId = `pmk-cat-embed-${_embedPortalSeq++}`;
        const origAction = this.env.services.action;
        useChildSubEnv({
            inDialog: true,
            dialogId: this.portalId,
            services: {
                ...this.env.services,
                action: {
                    ...origAction,
                    doAction: async (action, options) => {
                        if (action && action.type === "ir.actions.act_window_close") {
                            await this.props.onAdded();
                            return;
                        }
                        return origAction.doAction(action, options);
                    },
                    doActionButton: async (params) => {
                        const res = await origAction.doActionButton(params);
                        await this.props.onAdded();
                        return res;
                    },
                },
            },
        });
    }

    get viewProps() {
        return {
            type: "form",
            resModel: this.props.resModel,
            context: { default_order_id: this.props.orderId },
            display: { controlPanel: false },
        };
    }
}

export class InvoiceCatalogDialog extends Component {
    static template = "pmk_orders.InvoiceCatalogDialog";
    static components = { Dialog, EmbeddedWizardPane };
    static props = {
        orderId: Number,
        partnerId: { type: [Number, Boolean], optional: true },
        initialLineIds: { type: Array, optional: true },
        onAdded: Function,
        onOpenWizard: { type: Function, optional: true },
        close: Function,
    };

    setup() {
        this.categories = CATEGORIES;
        this.servicePresets = SERVICE_PRESETS;
        this.initialLineIds = (this.props.initialLineIds || []).slice();
        this._catTimer = null;
        this._refreshing = false;

        this.state = useState({
            activeCat: "zk",
            wizardNonce: 1,
            sessionLines: [],
            busy: false,
            // Услуги
            customServiceName: "",
            customServiceQty: "1",
            customServicePrice: "",
            // Каталог
            catQuery: "",
            catOnlyCustomer: false,
            catItems: [],
            catLoading: false,
        });

        onMounted(() => {
            this.loadCatalog("");
        });
    }

    get currentCategory() {
        return this.categories.find((c) => c.key === this.state.activeCat) || this.categories[0];
    }

    get sessionTotal() {
        return this.state.sessionLines.reduce((acc, l) => acc + (Number(l.price_total) || 0), 0);
    }

    categoryCount(key) {
        return this.state.sessionLines.filter((l) => l.icon_key === key).length;
    }

    selectCategory(key) {
        if (this.state.activeCat === key) {
            return;
        }
        this.state.activeCat = key;
        if (key === "catalog" && !this.state.catItems.length) {
            this.loadCatalog(this.state.catQuery);
        }
    }

    async refreshSessionLines(resetWizard = false) {
        if (this._refreshing) {
            return;
        }
        this._refreshing = true;
        try {
            const prevCount = this.state.sessionLines.length;
            const rows = await this.env.services.orm.call(
                "sale.order",
                "pmk_dialog_session_lines",
                [[this.props.orderId]],
                { exclude_ids: this.initialLineIds }
            );
            if (status(this) === "destroyed") {
                return;
            }
            const nextRows = rows || [];
            this.state.sessionLines = nextRows;
            if (nextRows.length > prevCount) {
                const diff = nextRows.length - prevCount;
                this.env.services.notification.add(
                    `Добавлено позиций: ${diff}`,
                    { type: "success" }
                );
                if (resetWizard) {
                    this.state.wizardNonce += 1;
                }
            }
            await this.props.onAdded();
        } finally {
            this._refreshing = false;
        }
    }

    async onWizardAdded() {
        await this.refreshSessionLines(true);
    }

    async onSessionQtyChange(line, ev) {
        const val = ev.target.value;
        const res = await this.env.services.orm.call(
            "sale.order",
            "pmk_dialog_update_line",
            [[this.props.orderId], line.id],
            { qty: val }
        );
        if (res && status(this) !== "destroyed") {
            line.qty = res.qty;
            line.price_total = res.price_total;
            await this.props.onAdded();
        }
    }

    async onSessionPriceChange(line, ev) {
        const val = ev.target.value;
        const res = await this.env.services.orm.call(
            "sale.order",
            "pmk_dialog_update_line",
            [[this.props.orderId], line.id],
            { price_unit: val }
        );
        if (res && status(this) !== "destroyed") {
            line.price_unit = res.price_unit;
            line.price_total = res.price_total;
            await this.props.onAdded();
        }
    }

    async removeSessionLine(line) {
        await this.env.services.orm.call(
            "sale.order",
            "pmk_dialog_delete_lines",
            [[this.props.orderId], [line.id]]
        );
        if (status(this) !== "destroyed") {
            this.state.sessionLines = this.state.sessionLines.filter((l) => l.id !== line.id);
            await this.props.onAdded();
        }
    }

    async discardSessionLines() {
        if (!this.state.sessionLines.length) {
            this.props.close();
            return;
        }
        const ids = this.state.sessionLines.map((l) => l.id);
        await this.env.services.orm.call(
            "sale.order",
            "pmk_dialog_delete_lines",
            [[this.props.orderId], ids]
        );
        await this.props.onAdded();
        this.props.close();
    }

    async loadCatalog(query) {
        this.state.catLoading = true;
        try {
            const rows = await this.env.services.orm.call(
                "sale.order",
                "pmk_quick_search_products",
                [],
                {
                    query: (query || "").trim(),
                    partner_id: this.props.partnerId || false,
                    limit: 30,
                }
            );
            if (status(this) !== "destroyed") {
                this.state.catItems = rows || [];
            }
        } catch (_e) {
            // тихо игнорируем
        } finally {
            if (status(this) !== "destroyed") {
                this.state.catLoading = false;
            }
        }
    }

    onCatalogInput(ev) {
        const q = ev.target.value;
        this.state.catQuery = q;
        if (this._catTimer) {
            clearTimeout(this._catTimer);
        }
        this._catTimer = setTimeout(() => this.loadCatalog(q), 180);
    }

    get filteredCatalogItems() {
        if (!this.state.catOnlyCustomer) {
            return this.state.catItems;
        }
        return this.state.catItems.filter((i) => Boolean(i.customer_name));
    }

    async _quickAddDirect(item) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await this.env.services.orm.call(
                "sale.order",
                "pmk_quick_add_lines",
                [[this.props.orderId], [item]]
            );
            await this.refreshSessionLines(false);
        } finally {
            if (status(this) !== "destroyed") {
                this.state.busy = false;
            }
        }
    }

    async addServicePreset(name) {
        await this._quickAddDirect({
            text: name,
            qty: 1,
            qty_explicit: true,
            price: 0,
            prod_type: "service",
        });
    }

    async addCustomService() {
        const name = (this.state.customServiceName || "").trim();
        if (!name) {
            return;
        }
        await this._quickAddDirect({
            text: name,
            qty: this.state.customServiceQty || 1,
            qty_explicit: true,
            price: this.state.customServicePrice === "" ? 0 : this.state.customServicePrice,
            prod_type: "service",
        });
        if (status(this) !== "destroyed") {
            this.state.customServiceName = "";
            this.state.customServicePrice = "";
        }
    }

    async addCatalogProduct(item) {
        await this._quickAddDirect({
            text: item.name,
            product_tmpl_id: item.id,
            qty: 1,
            qty_explicit: true,
            price: item.list_price || null,
        });
    }
}
