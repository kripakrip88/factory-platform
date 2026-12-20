/** @odoo-module **/
/**
 * Отдельная вкладка «Металл» (металл к закупке + оптимизатор форматов) внутри счёта:
 *   Изделия | Расчёт | Металл | МойСклад | Связи | Файлы
 *
 * Для каждой позиции листа/рулона и проката перебирает стандартные размеры
 * (1250×2500 / 1500×3000 / 1500×6000 / Бухта 1250 / Хлысты 6–12 м), показывает
 * % обрези и разницу в ₽, и позволяет в 1 клик переключить формат закупки.
 */

import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

const GROUP_LABELS = {
    all: "Все",
    sheet: "Лист / рулон",
    linear: "Прокат",
    fastener: "Метизы",
    paint: "Покрытие",
};

export class PmkInvoiceMetalTab extends Component {
    static template = "pmk_orders.InvoiceMetalTab";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.rootRef = useRef("root");

        this.state = useState({
            active: false,
            loading: false,
            refreshing: false,
            creatingReq: false,
            savingChoice: false,
            data: null,
            filterGroup: "all",
            expanded: {},
            openMenuKey: null,
            menuPos: { top: 0, left: 0 },
        });

        this._observer = null;
        this._wasActive = false;
        this._onDocClick = (ev) => {
            if (!this.state.openMenuKey) {
                return;
            }
            if (!ev.target.closest(".pmk-opt-popover") && !ev.target.closest(".pmk-opt-trigger")) {
                this.state.openMenuKey = null;
            }
        };

        onMounted(() => {
            document.addEventListener("mousedown", this._onDocClick, true);
            const pane = this.rootRef.el?.closest(".tab-pane");
            if (!pane) {
                this.state.active = true;
                this.loadMetal();
                return;
            }
            const syncActive = () => {
                const isActive = pane.classList.contains("active");
                if (isActive && !this._wasActive) {
                    this.state.active = true;
                    this.loadMetal();
                } else if (!isActive && this._wasActive) {
                    this.state.active = false;
                    this.state.openMenuKey = null;
                }
                this._wasActive = isActive;
            };
            syncActive();
            this._observer = new MutationObserver(syncActive);
            this._observer.observe(pane, { attributes: true, attributeFilter: ["class"] });
        });

        onWillUnmount(() => {
            document.removeEventListener("mousedown", this._onDocClick, true);
            if (this._observer) {
                this._observer.disconnect();
                this._observer = null;
            }
        });
    }

    get isSpecModel() {
        return this.props.record?.resModel === "pmk.metal.spec";
    }

    get orderId() {
        return this.isSpecModel ? false : this.props.record.resId;
    }

    get specId() {
        if (this.isSpecModel) {
            return this.props.record.resId;
        }
        const val = this.props.record.data.pmk_spec_id;
        return Array.isArray(val) ? val[0] : (val && val.id) || false;
    }

    get items() {
        return this.state.data?.items || [];
    }

    get groupPills() {
        const counts = {};
        for (const it of this.items) {
            const g = it.group || "sheet";
            counts[g] = (counts[g] || 0) + 1;
        }
        const pills = [{ key: "all", label: GROUP_LABELS.all, count: this.items.length }];
        for (const key of ["sheet", "linear", "fastener", "paint"]) {
            if (counts[key]) {
                pills.push({ key, label: GROUP_LABELS[key], count: counts[key] });
            }
        }
        return pills;
    }

    get filteredItems() {
        if (this.state.filterGroup === "all") {
            return this.items;
        }
        return this.items.filter((it) => it.group === this.state.filterGroup);
    }

    get visibleSummary() {
        if (this.state.filterGroup === "all") {
            return this.state.data;
        }
        const items = this.filteredItems;
        return {
            total_items: items.length,
            total_weight_kg: items.reduce((total, it) => total + (it.buy_weight_kg || it.weight_kg), 0),
            total_cost: items.reduce((total, it) => total + it.cost, 0),
            no_price_count: items.filter((it) => it.no_price).length,
        };
    }

    get activeMenuItem() {
        if (!this.state.openMenuKey) {
            return null;
        }
        return this.items.find((it) => it.key === this.state.openMenuKey) || null;
    }

    get menuStyle() {
        return `top:${this.state.menuPos.top}px;left:${this.state.menuPos.left}px;`;
    }

    setFilter(key) {
        this.state.filterGroup = key;
        this.state.openMenuKey = null;
    }

    toggleRow(item) {
        this.state.expanded[item.key] = !this.state.expanded[item.key];
    }

    get allExpanded() {
        const list = this.filteredItems;
        return list.length > 0 && list.every((it) => !!this.state.expanded[it.key]);
    }

    toggleExpandAll() {
        const next = !this.allExpanded;
        for (const it of this.filteredItems) {
            this.state.expanded[it.key] = next;
        }
    }

    shortBuySub(sub) {
        if (!sub) return "";
        // Убираем длинные приписки вроде «· прикидка (6 л.)» или «(чист. 34.0 м)» из компактной строки
        return String(sub).split("·")[0].replace(/\s*\(чист\.[^)]*\)/g, "").trim();
    }

    toggleOptionMenu(item, ev) {
        ev.stopPropagation();
        if (this.state.openMenuKey === item.key) {
            this.state.openMenuKey = null;
            return;
        }
        const rect = ev.currentTarget.getBoundingClientRect();
        const menuW = 470;
        const left = Math.max(12, Math.min(rect.left, window.innerWidth - menuW - 12));
        const top = Math.min(rect.bottom + 6, window.innerHeight - 260);
        this.state.menuPos = { top, left };
        this.state.openMenuKey = item.key;
    }

    async pickOption(item, opt) {
        if (!this.specId || this.state.savingChoice) {
            return;
        }
        this.state.openMenuKey = null;
        if (item.selected_code === opt.code) {
            return;
        }
        this.state.savingChoice = true;
        try {
            const data = await this.orm.call(
                "pmk.metal.spec",
                "pmk_set_buy_choice",
                [[this.specId], item.key, opt.code]
            );
            this.state.data = data;
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось сохранить формат закупки",
                { type: "danger" }
            );
        } finally {
            this.state.savingChoice = false;
        }
    }

    wasteClass(pct) {
        if (pct <= 15) {
            return "is-good";
        }
        if (pct <= 35) {
            return "is-mid";
        }
        return "is-high";
    }

    fmtMoney(val) {
        if (!val) {
            return "—";
        }
        return `${Math.round(val).toLocaleString("ru-RU")} ₽`;
    }

    fmtNum(val, digits = 1) {
        if (!val) {
            return "—";
        }
        return Number(val).toLocaleString("ru-RU", {
            minimumFractionDigits: digits,
            maximumFractionDigits: digits,
        });
    }

    async loadMetal() {
        if (!this.specId) {
            this.state.data = null;
            return;
        }
        this.state.loading = !this.state.data;
        try {
            const data = this.orderId
                ? await this.orm.call("sale.order", "pmk_sync_metal_tab", [[this.orderId]])
                : await this.orm.call("pmk.metal.spec", "pmk_metal_purchase_tab", [[this.specId]]);
            this.state.data = data;
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось загрузить металл к закупке",
                { type: "danger" }
            );
        } finally {
            this.state.loading = false;
        }
    }

    async onRefreshPrices() {
        if (!this.specId || this.state.refreshing) {
            return;
        }
        this.state.refreshing = true;
        try {
            await this.orm.call("pmk.metal.spec", "action_refresh_prices", [[this.specId]]);
            await this.loadMetal();
            this.notification.add("Цены поставщиков перечитаны", { type: "success" });
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось перечитать цены",
                { type: "danger" }
            );
        } finally {
            this.state.refreshing = false;
        }
    }

    async onCreatePurchaseRequest() {
        if ((!this.orderId && !this.specId) || this.state.creatingReq) {
            return;
        }
        this.state.creatingReq = true;
        try {
            const act = this.orderId
                ? await this.orm.call("sale.order", "action_pmk_metal_purchase_request", [[this.orderId]])
                : await this.orm.call("pmk.metal.spec", "action_pmk_spec_purchase_request", [[this.specId]]);
            if (act) {
                await this.action.doAction(act);
            }
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось сформировать заявку на закупку",
                { type: "danger" }
            );
        } finally {
            this.state.creatingReq = false;
        }
    }
}

registry.category("view_widgets").add("pmk_invoice_metal_tab", {
    component: PmkInvoiceMetalTab,
});
