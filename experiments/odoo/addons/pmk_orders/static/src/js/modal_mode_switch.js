/** @odoo-module **/
/**
 * Компактный сегментный переключатель режимов в заголовке модального окна (2026-12-12).
 *
 * Переносит переключатель («Партия | Один зонт», «Каталог | Одна закладная» и т.д.)
 * из тела формы прямо в .modal-header рядом с заголовком, экономя ~40 px высоты.
 */
import { Component, onMounted, onWillUnmount, useRef } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

export class ModalModeSwitch extends Component {
    static template = "pmk_orders.ModalModeSwitch";
    static props = {
        ...standardFieldProps,
        labels: { type: Object, optional: true },
    };

    setup() {
        this.pillRef = useRef("pill");
        this.anchorParent = null;

        onMounted(() => {
            const el = this.pillRef.el;
            if (!el) return;
            const modal = el.closest(".modal");
            const header = modal && modal.querySelector(".modal-header");
            if (!header) return;
            this.anchorParent = el.parentElement;
            const closeBtn = header.querySelector(".btn-close");
            header.classList.add("pmk-modal-header--with-switch");
            if (closeBtn) {
                header.insertBefore(el, closeBtn);
            } else {
                header.appendChild(el);
            }
        });

        onWillUnmount(() => {
            const el = this.pillRef.el;
            if (el && el.parentElement && el.parentElement.classList.contains("modal-header")) {
                el.parentElement.classList.remove("pmk-modal-header--with-switch");
                el.remove();
            }
        });
    }

    get options() {
        const sel = this.props.record.fields[this.props.name]?.selection || [];
        const custom = this.props.labels || {};
        return sel.map(([value, label]) => ({
            value,
            label: custom[value] || label.replace(/\s*\([^)]*\)\s*/g, "").trim(),
        }));
    }

    get current() {
        return this.props.record.data[this.props.name];
    }

    async select(val) {
        if (val === this.current) return;
        await this.props.record.update({ [this.props.name]: val });
    }
}

registry.category("fields").add("pmk_modal_mode_switch", {
    component: ModalModeSwitch,
    supportedTypes: ["selection"],
    extractProps({ options }) {
        return { labels: options?.labels || {} };
    },
});
