/** @odoo-module **/
/**
 * Вкладка «Расчёт» прямо внутри счёта покупателю — ЕДИНОЕ ПОЛОТНО без
 * вложенных вкладок («Металлоизделия / Конструкции / Металл / Цены»).
 *
 * Структура сверху вниз:
 *   1. Компактная шапка документа (СМ-… · Открыть отдельно ↗ | Перечитать цены)
 *   2. 4 KPI-карточки в один ряд (Цена клиенту · Металл · Маржа · Вес)
 *   3. Единый список ВСЕХ позиций расчёта с фильтр-пилюлями категорий:
 *      - раскрытие ▸ показывает живой Excel-Бутик прямо под строкой (для
 *        конструкций/ручных) или параметры (для доборки/вентзонтов);
 *      - кнопка 🧮 открывает широкий модальный Бутик по позиции;
 *      - внизу единая строка быстрого ввода (Enter / Ctrl+V).
 *   4. Сворачиваемый блок «Металл к закупке» ниже на том же полотне.
 */

import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { markup } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";
import { PmkButikProductDialog, PmkSingleProductButikGrid, PmkUnifiedCalcButikGrid } from "./butik_product_modal";

const SOURCE_LABELS = {
    metal: "Конструкции",
    manual: "Вручную",
    dobor: "Доборка",
    vent: "Вентзонты",
    bolt: "Болты",
};

export class PmkInvoiceCalcTab extends Component {
    static template = "pmk_orders.InvoiceCalcTab";
    static components = { PmkSingleProductButikGrid, PmkUnifiedCalcButikGrid };
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.rootRef = useRef("root");

        this.state = useState({
            active: false,
            loading: false,
            busy: false,
            refreshing: false,
            data: null,
            filterSource: "all",
            expanded: {},
            metalOpen: false,
            entryText: "",
            adding: false,
            reloadSeq: 0,
        });

        this._observer = null;
        this._wasActive = false;

        onMounted(() => {
            const pane = this.rootRef.el?.closest(".tab-pane");
            if (!pane) {
                this.state.active = true;
                this.loadDashboard();
                return;
            }
            const syncActive = async () => {
                const isActive = pane.classList.contains("active");
                if (isActive && !this._wasActive) {
                    this._wasActive = true;
                    this.state.active = true;
                    // Если на вкладке «Изделия» поменяли кол-во/цену и не нажали «Сохранить» —
                    // сохраняем счёт перед загрузкой Расчёта, чтобы изменения сразу ушли в spec.
                    try {
                        if (this.props.record && (await this.props.record.isDirty())) {
                            await this.props.record.save();
                        }
                    } catch {
                        // ignore save error (e.g. validation)
                    }
                    await this.loadDashboard();
                    this.state.reloadSeq += 1;
                } else if (!isActive && this._wasActive) {
                    this._wasActive = false;
                    this.state.active = false;
                    // При возврате на вкладку «Изделия» тихо обновляем счёт.
                    this._reloadInvoice();
                }
            };
            syncActive();
            this._observer = new MutationObserver(syncActive);
            this._observer.observe(pane, { attributes: true, attributeFilter: ["class"] });
        });

        onWillUnmount(() => {
            if (this._observer) {
                this._observer.disconnect();
                this._observer = null;
            }
        });
    }

    get orderId() {
        return this.props.record.resId;
    }

    get specId() {
        const val = this.props.record.data.pmk_spec_id;
        return Array.isArray(val) ? val[0] : (val && val.id) || false;
    }

    get specName() {
        const val = this.props.record.data.pmk_spec_id;
        if (Array.isArray(val)) {
            return val[1] || "";
        }
        return (val && val.display_name) || this.state.data?.spec_name || "";
    }

    get isReadonly() {
        const d = this.props.record.data;
        return Boolean(d.pmk_is_revision || d.locked || d.state === "cancel");
    }

    get mockSpecRecord() {
        return {
            resId: this.specId,
            isDirty: async () => false,
        };
    }

    get allRows() {
        return this.state.data?.rows || [];
    }

    get sourcePills() {
        const counts = {};
        for (const r of this.allRows) {
            const s = r.source || "manual";
            counts[s] = (counts[s] || 0) + 1;
        }
        const pills = [{ key: "all", label: "Все", count: this.allRows.length }];
        for (const key of ["metal", "manual", "dobor", "vent", "bolt"]) {
            if (counts[key]) {
                pills.push({ key, label: SOURCE_LABELS[key] || key, count: counts[key] });
            }
        }
        return pills;
    }

    get filteredRows() {
        if (this.state.filterSource === "all") {
            return this.allRows;
        }
        return this.allRows.filter((r) => (r.source || "manual") === this.state.filterSource);
    }

    get metalRows() {
        return this.state.data?.metal_rows || [];
    }

    sourceLabel(source) {
        return SOURCE_LABELS[source] || source || "Изделие";
    }

    fmtMoney(val) {
        if (!val) {
            return "0 ₽";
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

    sketch(svg) {
        return svg ? markup(svg) : "";
    }

    async loadDashboard() {
        const sid = this.specId;
        if (!sid) {
            this.state.data = null;
            return;
        }
        this.state.loading = !this.state.data;
        try {
            const data = this.orderId
                ? await this.orm.call("sale.order", "pmk_sync_calc_tab", [[this.orderId]])
                : await this.orm.call("pmk.metal.spec", "pmk_invoice_calc_dashboard", [[sid]]);
            this.state.data = data;
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось загрузить данные расчёта",
                { type: "danger" }
            );
        } finally {
            this.state.loading = false;
        }
    }

    async _reloadInvoice() {
        try {
            const record = this.props.record;
            if (!record || !record.resId) {
                return;
            }
            await record.load();
        } catch {
            // форма могла уже закрыться
        }
    }

    setFilter(key) {
        this.state.filterSource = key;
    }

    toggleRow(row) {
        this.state.expanded[row.key] = !this.state.expanded[row.key];
    }

    toggleMetal() {
        this.state.metalOpen = !this.state.metalOpen;
    }

    onOpenButikModal(row) {
        if (!row.product_id || !this.specId) {
            return;
        }
        this.dialog.add(
            PmkButikProductDialog,
            {
                specId: this.specId,
                productId: row.product_id,
                title: row.name || "Калькулятор позиции",
            },
            {
                onClose: async () => {
                    await this.loadDashboard();
                    await this._reloadInvoice();
                },
            }
        );
    }

    async onGridChanged() {
        await this.loadDashboard();
        await this._reloadInvoice();
    }

    async onDeleteRow(row) {
        if (!this.specId || this.isReadonly) {
            return;
        }
        try {
            await this.orm.call("pmk.metal.spec", "pmk_summary_delete", [[this.specId], row.key]);
            await this.loadDashboard();
            await this._reloadInvoice();
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось удалить позицию",
                { type: "danger" }
            );
        }
    }

    onEntryInput(ev) {
        this.state.entryText = ev.target.value;
    }

    async onEntryKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            await this._submitLines([this.state.entryText]);
        }
    }

    async onEntryPaste(ev) {
        const text = ev.clipboardData?.getData("text/plain") || "";
        const lines = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        if (lines.length > 1) {
            ev.preventDefault();
            await this._submitLines(lines);
        }
    }

    async _submitLines(lines) {
        const clean = lines.map((s) => (s || "").trim()).filter(Boolean);
        if (!clean.length || !this.specId || this.state.adding) {
            return;
        }
        this.state.adding = true;
        try {
            await this.orm.call("pmk.metal.spec", "pmk_summary_add", [[this.specId], clean]);
            this.state.entryText = "";
            await this.loadDashboard();
            await this._reloadInvoice();
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось добавить позицию",
                { type: "danger" }
            );
        } finally {
            this.state.adding = false;
        }
    }

    async onStartCalc() {
        if (!this.orderId || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            if (this.props.record.dirty) {
                await this.props.record.save();
            }
            const res = await this.orm.call("sale.order", "pmk_ensure_spec", [[this.orderId]]);
            await this._reloadInvoice();
            await this.loadDashboard();
            if (res?.spec_name) {
                this.notification.add(`Создан расчёт ${res.spec_name}`, { type: "success" });
            }
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось создать расчёт",
                { type: "danger" }
            );
        } finally {
            this.state.busy = false;
        }
    }

    async onOpenSeparate() {
        if (!this.specId) {
            return;
        }
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "pmk.metal.spec",
            res_id: this.specId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async onRefreshPrices() {
        if (!this.specId || this.state.refreshing) {
            return;
        }
        this.state.refreshing = true;
        try {
            await this.orm.call("pmk.metal.spec", "action_refresh_prices", [[this.specId]]);
            await this.loadDashboard();
            await this._reloadInvoice();
            this.notification.add("Цены на металлопрокат перечитаны", { type: "success" });
        } catch (err) {
            this.notification.add(
                err?.data?.message || err?.message || "Не удалось перечитать цены",
                { type: "danger" }
            );
        } finally {
            this.state.refreshing = false;
        }
    }
}

registry.category("view_widgets").add("pmk_invoice_calc_tab", {
    component: PmkInvoiceCalcTab,
});
