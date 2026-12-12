/** @odoo-module **/
/**
 * Выпадающее меню «Подобрать ▾» под строками счёта покупателю (2026-12-11).
 *
 * Список калькуляторов одинаков для всех счетов: прогревается один раз в фоне
 * и кешируется на сессию — кнопка «Подобрать ▾» открывается мгновенно (0 мс).
 */
import { Component, useState } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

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

function fetchPickerItems(orm, orderId) {
    if (cachedPickerItems) {
        return Promise.resolve(cachedPickerItems);
    }
    if (!inflightPickerLoad) {
        inflightPickerLoad = orm
            .call("sale.order", "pmk_picker_menu", [orderId ? [orderId] : []])
            .then((items) => {
                cachedPickerItems = items || [];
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
    static components = { Dropdown, DropdownItem };
    static props = { ...standardWidgetProps };

    setup() {
        this.state = useState({
            items: cachedPickerItems || [],
            loaded: Boolean(cachedPickerItems),
        });
        this.load = this.load.bind(this);
        // Тихий фоновый прогрев сразу после открытия счёта
        if (!cachedPickerItems) {
            fetchPickerItems(this.env.services.orm, this.props.record.resId)
                .then((items) => {
                    this.state.items = items;
                    this.state.loaded = true;
                })
                .catch(() => {});
        }
    }

    async load() {
        if (cachedPickerItems) {
            this.state.items = cachedPickerItems;
            this.state.loaded = true;
            return;
        }
        const items = await fetchPickerItems(this.env.services.orm, this.props.record.resId);
        this.state.items = items;
        this.state.loaded = true;
    }

    async run(item) {
        const record = this.props.record;
        if (record.isNew || (await record.isDirty())) {
            const saved = await record.save();
            if (!saved) {
                return;
            }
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
                context: { default_order_id: record.resId },
            };
        } else {
            action = await this.env.services.orm.call(
                "sale.order",
                item.method,
                [[record.resId]]
            );
        }
        if (action) {
            if (action.type === "ir.actions.act_window" && !action.views) {
                action.views = [[false, action.view_mode || "form"]];
            }
            await this.env.services.action.doAction(action, {
                onClose: () => record.load(),
            });
        } else {
            await record.load();
        }
    }
}

registry.category("view_widgets").add("pmk_invoice_picker_menu", {
    component: InvoicePickerMenu,
});
