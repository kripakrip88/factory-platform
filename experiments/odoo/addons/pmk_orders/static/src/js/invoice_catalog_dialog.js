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
import { Component, onMounted, onWillUnmount, status, useChildSubEnv, useRef, useState } from "@odoo/owl";

const CATALOG_SIZE_KEY = "pmk_catalog_dlg_size_v1";
import { Dialog } from "@web/core/dialog/dialog";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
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
        this.dlgRoot = useRef("dlgRoot");
        this.categories = CATEGORIES;
        this.servicePresets = SERVICE_PRESETS;
        this.initialLineIds = (this.props.initialLineIds || []).slice();
        this._catTimer = null;
        this._refreshing = false;
        this._resizeCleanup = null;

        this.state = useState({
            activeCat: "zk",
            wizardNonce: 1,
            sessionLines: [],
            busy: false,
            isFullscreen: false,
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
            this._restoreDialogSize();
            this.loadCatalog("");
        });

        onWillUnmount(() => {
            if (this._resizeCleanup) {
                this._resizeCleanup();
                this._resizeCleanup = null;
            }
        });
    }

    _getModalEls() {
        const el = this.dlgRoot.el;
        if (!el) return {};
        return {
            modalDialog: el.closest(".modal-dialog"),
            modalContent: el.closest(".modal-content"),
        };
    }

    _applyDialogSize(widthPx, heightPx) {
        const { modalDialog, modalContent } = this._getModalEls();
        if (!modalDialog || !modalContent) return;
        modalDialog.style.maxWidth = "96vw";
        modalDialog.style.width = widthPx ? `${widthPx}px` : "";
        modalContent.style.height = heightPx ? `${heightPx}px` : "";
    }

    _restoreDialogSize() {
        try {
            const raw = window.localStorage.getItem(CATALOG_SIZE_KEY);
            if (!raw) return;
            const saved = JSON.parse(raw);
            if (saved && saved.width && saved.height) {
                const maxW = Math.floor(window.innerWidth * 0.96);
                const maxH = Math.floor(window.innerHeight * 0.94);
                const w = Math.min(maxW, Math.max(720, Number(saved.width)));
                const h = Math.min(maxH, Math.max(480, Number(saved.height)));
                this._applyDialogSize(w, h);
            }
        } catch {
            // ignore
        }
    }

    toggleFullscreen() {
        const { modalDialog, modalContent } = this._getModalEls();
        if (!modalDialog || !modalContent) return;
        const next = !this.state.isFullscreen;
        this.state.isFullscreen = next;
        if (next) {
            modalDialog.style.maxWidth = "96vw";
            modalDialog.style.width = "94vw";
            modalContent.style.height = "90vh";
        } else {
            this._applyDialogSize(0, 0);
            this._restoreDialogSize();
        }
    }

    onResizeStart(ev) {
        if (ev.button !== 0) return;
        ev.preventDefault();
        const { modalDialog, modalContent } = this._getModalEls();
        if (!modalDialog || !modalContent) return;
        this.state.isFullscreen = false;
        const rect = modalContent.getBoundingClientRect();
        const startX = ev.clientX;
        const startY = ev.clientY;
        const startW = rect.width;
        const startH = rect.height;

        const onMove = (moveEv) => {
            const maxW = Math.floor(window.innerWidth * 0.96);
            const maxH = Math.floor(window.innerHeight * 0.94);
            const w = Math.round(Math.min(maxW, Math.max(720, startW + (moveEv.clientX - startX))));
            const h = Math.round(Math.min(maxH, Math.max(480, startH + (moveEv.clientY - startY))));
            this._applyDialogSize(w, h);
        };

        const onUp = () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
            this._resizeCleanup = null;
            const finalRect = modalContent.getBoundingClientRect();
            try {
                window.localStorage.setItem(
                    CATALOG_SIZE_KEY,
                    JSON.stringify({
                        width: Math.round(finalRect.width),
                        height: Math.round(finalRect.height),
                    })
                );
            } catch {
                // ignore
            }
        };

        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
        this._resizeCleanup = () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
        };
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

    _hasUncommittedCalcRows() {
        const root = this.dlgRoot?.el;
        if (!root) return false;
        const embed = root.querySelector(".pmk-cat-embed");
        if (!embed) return false;
        const addBtn = embed.querySelector(".pmk-cat-embed-footer button.btn-primary, .pmk-cat-embed-footer button[name='action_add_to_invoice']");
        if (!addBtn || addBtn.disabled) return false;
        // Проверяем заполненные строки в batch-гридах (доборки, зонты, болты, закладные и т.д.)
        const batchInputs = embed.querySelectorAll(
            ".pmk-vg__tbl tbody input[data-col='title'], " +
            ".pmk-vg__tbl tbody input[data-col='dev_expr'], " +
            ".pmk-vg__tbl tbody input[data-col='mark'], " +
            ".pmk-vg__tbl tbody input[data-col='name'], " +
            ".pmk-zk-grid tbody input[data-col='mark']"
        );
        for (const inp of batchInputs) {
            if (String(inp.value || "").trim().length > 0) {
                return true;
            }
        }
        // Каталог закладных: введённое количество > 0
        const catInputs = embed.querySelectorAll(".pmk-zk-cat input[type='number'], .pmk-zk-cat input.pmk-zk-cat__qty");
        for (const inp of catInputs) {
            if (parseFloat(inp.value || "0") > 0) {
                return true;
            }
        }
        return false;
    }

    tryClose() {
        if (!this._hasUncommittedCalcRows()) {
            this.props.close();
            return;
        }
        this.env.services.dialog.add(ConfirmationDialog, {
            title: "Есть недобавленные позиции",
            body: "Вы ввели позиции в калькуляторе, но не нажали «Добавить в счёт». Добавить их перед закрытием?",
            confirmLabel: "Добавить в счёт и закрыть",
            cancelLabel: "Закрыть без добавления",
            confirm: async () => {
                const root = this.dlgRoot?.el;
                const addBtn = root?.querySelector(".pmk-cat-embed-footer button.btn-primary, .pmk-cat-embed-footer button[name='action_add_to_invoice']");
                if (addBtn) {
                    addBtn.click();
                    await new Promise((r) => setTimeout(r, 600));
                }
                if (status(this) !== "destroyed") {
                    this.props.close();
                }
            },
            cancel: () => {
                if (status(this) !== "destroyed") {
                    this.props.close();
                }
            },
        });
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
