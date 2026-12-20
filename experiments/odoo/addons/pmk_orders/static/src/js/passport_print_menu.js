/** @odoo-module **/
import { Component } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

export class PassportPrintMenu extends Component {
    static template = "pmk_orders.PassportPrintMenu";
    static components = { Dropdown, DropdownItem };
    static props = { ...standardWidgetProps };

    async printForm(docForm, fmt) {
        const record = this.props.record;
        if (!record) {
            return;
        }
        if (record.isNew || (await record.isDirty())) {
            const saved = await record.save();
            if (!saved) {
                return;
            }
        }
        const action = await this.env.services.orm.call(
            record.resModel,
            "action_print_form",
            [[record.resId], docForm, fmt]
        );
        if (action) {
            await this.env.services.action.doAction(action);
        }
        await record.load();
    }
}

registry.category("view_widgets").add("pmk_passport_print_menu", {
    component: PassportPrintMenu,
});
