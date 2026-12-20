/** @odoo-module **/

import { Component, useState, onMounted, onWillUnmount } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

export class PmkCertScanWidget extends Component {
    static template = "pmk_orders.PmkCertScanWidget";
    static props = { ...standardFieldProps };

    setup() {
        this.state = useState({ modalOpen: false });
        this._onKeyDown = (ev) => {
            if (ev.key === "Escape" && this.state.modalOpen) {
                this.state.modalOpen = false;
            }
        };
        onMounted(() => window.addEventListener("keydown", this._onKeyDown));
        onWillUnmount(() => window.removeEventListener("keydown", this._onKeyDown));
    }

    get meta() {
        const raw = this.props.record.data[this.props.name];
        if (!raw) return { has_file: false };
        try {
            return JSON.parse(raw);
        } catch {
            return { has_file: false };
        }
    }

    get thumbUrl() {
        const m = this.meta;
        if (!m.url) return "";
        return m.is_pdf
            ? `${m.url}#page=1&toolbar=0&navpanes=0&scrollbar=0&view=Fit`
            : m.url;
    }

    get modalUrl() {
        const m = this.meta;
        if (!m.url) return "";
        return m.is_pdf ? `${m.url}#view=FitH` : m.url;
    }

    get badgeText() {
        const m = this.meta;
        if (m.is_pdf) {
            return m.pages ? `PDF · ${m.pages} стр.` : "PDF";
        }
        if (m.is_img) return "Скан";
        return "Файл";
    }

    get sizeText() {
        const kb = this.meta.size_kb || 0;
        if (!kb) return "";
        if (kb >= 1024) return `${(kb / 1024).toFixed(1).replace(".", ",")} МБ`;
        return `${kb} КБ`;
    }

    openModal() {
        if (!this.meta.has_file) return;
        this.state.modalOpen = true;
    }

    closeModal() {
        this.state.modalOpen = false;
    }
}

registry.category("fields").add("pmk_cert_scan", {
    component: PmkCertScanWidget,
    supportedTypes: ["text", "char"],
});
