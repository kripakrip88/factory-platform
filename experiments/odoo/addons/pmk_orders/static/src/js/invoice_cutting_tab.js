/** @odoo-module **/
import { Component, markup, onWillUpdateProps, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

/**
 * Вкладка «Раскрой» внутри карточки счёта покупателю (перед «Металл»).
 *
 * 4 компактные сворачиваемые секции (аккордеоны) по типам раскроя:
 *  1) 1D · Металлопрокат (хлысты 6 / 9 / 11,7 / 12 м + визуальные карты реза)
 *  2) 2D · Лист и пластины (гильотина / лазер — SVG-карты раскроя по форматам поставщика)
 *  3) Гильотина · Доборка (переключатель Стандарт 1250×2500 / Бухта 1250 + карты полос)
 *  4) Лазер · Вентзонты (матрица «Свес 150…125 × Склад 2500 / Бухта» из pmk_vent_nest + запуск в фоне)
 *
 * Любой выбор на «Раскрое» сразу сохраняется в расчёте и автоматически подтягивается на вкладке «Металл».
 */
export class PmkInvoiceCuttingTab extends Component {
    static template = "pmk_orders.InvoiceCuttingTab";
    static props = {
        record: Object,
        readonly: { type: Boolean, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = useState({
            loading: false,
            busyAction: false,
            loaded: false,
            data: null,
            error: "",
            openSections: {
                linear: false,
                sheet: false,
                dobor: false,
                vent: false,
            },
            lightboxUrl: "",
            sheetModal: null,
        });
        this._lastOrderId = null;

        if (this.props.record?.resId) {
            this._load();
        }
        onWillUpdateProps((nextProps) => {
            const nextId = nextProps.record?.resId;
            if (nextId && nextId !== this._lastOrderId) {
                this._load(nextId);
            }
        });
    }

    get isSpecModel() {
        return this.props.record?.resModel === "pmk.metal.spec";
    }

    get orderId() {
        return this.isSpecModel ? false : (this.props.record?.resId || false);
    }

    get specId() {
        if (this.isSpecModel) {
            return this.props.record?.resId || false;
        }
        return this.state.data?.spec_id || false;
    }

    async _load(explicitId) {
        const resId = explicitId || this.props.record?.resId;
        if (!resId) return;
        this._lastOrderId = resId;
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = this.isSpecModel
                ? await this.orm.call("pmk.metal.spec", "pmk_cutting_tab", [[resId]])
                : await this.orm.call("sale.order", "pmk_sync_cutting_tab", [[resId]]);
            this._applyData(data);
        } catch (err) {
            this.state.error = err?.data?.message || err?.message || "Не удалось загрузить раскрой.";
        } finally {
            this.state.loading = false;
            this.state.loaded = true;
        }
    }

    _applyData(data) {
        if (!data) {
            this.state.data = null;
            return;
        }
        // Преобразуем SVG-карты доборки в безопасный markup для t-out
        for (const d of (data.dobor_items || [])) {
            d.maps_markup = d.maps_html ? markup(d.maps_html) : "";
        }
        this.state.data = data;
    }

    toggleSection(sec) {
        this.state.openSections[sec] = !this.state.openSections[sec];
    }

    get allSectionsOpen() {
        const d = this.state.data;
        if (!d) return false;
        const keys = [];
        if (d.linear_items?.length) keys.push("linear");
        if (d.sheet_items?.length) keys.push("sheet");
        if (d.dobor_items?.length) keys.push("dobor");
        if (d.vent_orders?.length) keys.push("vent");
        return keys.length > 0 && keys.every((k) => !!this.state.openSections[k]);
    }

    toggleAllSections() {
        const next = !this.allSectionsOpen;
        this.state.openSections.linear = next;
        this.state.openSections.sheet = next;
        this.state.openSections.dobor = next;
        this.state.openSections.vent = next;
    }

    async onRefresh() {
        await this._load();
    }

    async onSelectOption(itemKey, optCode) {
        if (!this.specId || this.state.busyAction) return;
        this.state.busyAction = true;
        try {
            await this.orm.call("pmk.metal.spec", "pmk_set_buy_choice", [[this.specId], itemKey, optCode]);
            const data = await this.orm.call("pmk.metal.spec", "pmk_cutting_tab", [[this.specId]]);
            this._applyData(data);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Не удалось сохранить выбор.", {
                type: "danger",
            });
        } finally {
            this.state.busyAction = false;
        }
    }

    async onDoborSource(doborOrderId, source) {
        if (!this.specId || this.state.busyAction) return;
        this.state.busyAction = true;
        try {
            const data = await this.orm.call(
                "pmk.metal.spec",
                "pmk_set_dobor_cut_source",
                [[this.specId], doborOrderId, source]
            );
            this._applyData(data);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Не удалось переключить раскрой доборки.", {
                type: "danger",
            });
        } finally {
            this.state.busyAction = false;
        }
    }

    async onVentStartNest(ventOrderId) {
        if (!this.specId || this.state.busyAction) return;
        this.state.busyAction = true;
        try {
            const data = await this.orm.call(
                "pmk.metal.spec",
                "pmk_start_vent_nest",
                [[this.specId], ventOrderId]
            );
            this._applyData(data);
            this.notification.add(
                "Раскрой и перебор свеса запущены в фоне. Можно работать дальше — по готовности нажмите «Обновить».",
                { type: "info" }
            );
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Не удалось запустить раскрой зонтов.", {
                type: "danger",
            });
        } finally {
            this.state.busyAction = false;
        }
    }

    async onVentPickCell(matId, sves, source, hasError) {
        if (hasError || !this.specId || this.state.busyAction) return;
        this.state.busyAction = true;
        try {
            const data = await this.orm.call(
                "pmk.metal.spec",
                "pmk_set_vent_nest_choice",
                [[this.specId], matId, sves, source]
            );
            this._applyData(data);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Не удалось сохранить выбор раскроя.", {
                type: "danger",
            });
        } finally {
            this.state.busyAction = false;
        }
    }

    openLightbox(url) {
        this.state.lightboxUrl = url ? `${url}?t=${Date.now()}` : "";
    }

    closeLightbox() {
        this.state.lightboxUrl = "";
    }

    openSheetModal(item, drw) {
        this.state.sheetModal = { item, drw };
    }

    closeSheetModal() {
        this.state.sheetModal = null;
    }

    fmtMoney(val) {
        if (!val) return "—";
        return `${Math.round(val).toLocaleString("ru-RU")} ₽`;
    }

    fmtKg(val) {
        if (!val && val !== 0) return "—";
        return Number(val).toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    }

    wasteClass(pct) {
        if (pct <= 12) return "is-good";
        if (pct <= 28) return "is-mid";
        return "is-high";
    }

    get totalSectionsCount() {
        const d = this.state.data;
        if (!d) return 0;
        return (
            (d.linear_items?.length ? 1 : 0) +
            (d.sheet_items?.length ? 1 : 0) +
            (d.dobor_items?.length ? 1 : 0) +
            (d.vent_orders?.length ? 1 : 0)
        );
    }
}

registry.category("view_widgets").add("pmk_invoice_cutting_tab", {
    component: PmkInvoiceCuttingTab,
});
