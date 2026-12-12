/** @odoo-module **/
/**
 * Компактная инженерная SVG-иконка категории в строках счёта покупателю (2026-12-11).
 */
import { Component } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const TITLES = {
    vent: "Зонт вентиляционный",
    dobor: "Доборный элемент",
    plate: "Пластина (лазерная резка)",
    fence3d: "3D-забор (комплектация)",
    ebk: "Элементы безопасности кровли (ЭБК)",
    gutter: "Водосточная система",
    bolt: "Фундаментный болт (ГОСТ)",
    zk: "Закладная МН (1.400)",
    kolodec: "Изделие колодца (ТПР)",
    service: "Услуга",
    metal: "Металлоконструкция / изделие",
};

export class LineIconField extends Component {
    static template = "pmk_orders.LineIconField";
    static props = { ...standardFieldProps };

    get key() {
        return this.props.record.data[this.props.name] || "";
    }

    get title() {
        return TITLES[this.key] || "";
    }
}

registry.category("fields").add("pmk_line_icon", {
    component: LineIconField,
    supportedTypes: ["char"],
});
