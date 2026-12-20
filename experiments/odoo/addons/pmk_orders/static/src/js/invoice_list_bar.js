/** @odoo-module **/
/**
 * Список «Счета покупателям»:
 *   - Вешает класс pmk-inv-list на корень списка (для чистой шапки без дубля
 *     заголовка, скрытия постоянной шестерёнки ⚙ и сбалансированных колонок).
 */

import { patch } from "@web/core/utils/patch";
import { registry } from "@web/core/registry";
import { FloatField, floatField } from "@web/views/fields/float/float_field";
import { ListController } from "@web/views/list/list_controller";

patch(ListController.prototype, {
    get pmkIsInvoiceList() {
        return this.props.resModel === "sale.order" && !this.env.inDialog;
    },

    get className() {
        const base = super.className;
        return this.pmkIsInvoiceList ? `${base} pmk-inv-list` : base;
    },
});

/**
 * Количество без лишних нулей после запятой: 1,000 → 1, 2,500 → 2,5.
 */
export class PmkQtyFloatField extends FloatField {
    get formattedValue() {
        const raw = super.formattedValue;
        if (!raw || typeof raw !== "string") {
            return raw;
        }
        return raw.replace(/([,.]\d*?[1-9])0+$/, "$1").replace(/[,.]0+$/, "");
    }
}

registry.category("fields").add("pmk_qty", {
    ...floatField,
    component: PmkQtyFloatField,
});
