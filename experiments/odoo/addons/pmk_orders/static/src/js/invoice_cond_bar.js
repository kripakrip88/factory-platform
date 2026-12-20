/** @odoo-module **/
/**
 * Компактная сводка условий в шапке счёта покупателю (Вариант 1, Антон 14.12.2026):
 *  - При создании нового счёта (record.isNew) панель условий раскрыта;
 *  - После сохранения нового счёта и при открытии любого сохранённого — свёрнута в 1 строку;
 *  - По клику на полосу условий плавно раскрывается/сворачивается 4-колоночная панель.
 */
import { Component, onMounted, onPatched, onWillUpdateProps, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

export class PmkInvoiceCondBar extends Component {
    static template = "pmk_orders.InvoiceCondBar";
    static props = { ...standardWidgetProps };

    setup() {
        this.rootRef = useRef("root");
        const rec = this.props.record;
        this._wasNew = Boolean(rec?.isNew);
        this._lastResId = rec?.resId || false;
        this.state = useState({
            open: Boolean(rec?.isNew),
        });

        onMounted(() => {
            this._syncDrawer();
            this._syncHeadToggle();
        });
        onPatched(() => {
            this._syncDrawer();
            this._syncHeadToggle();
        });

        onWillUpdateProps((nextProps) => {
            const nextRec = nextProps.record;
            const nextIsNew = Boolean(nextRec?.isNew);
            const nextId = nextRec?.resId || false;

            if (this._wasNew && !nextIsNew && nextId) {
                // Новый счёт только что сохранён → сворачиваем условия
                this.state.open = false;
            } else if (nextId !== this._lastResId) {
                // Перешли на другой счёт (или нажали «Новое»)
                this.state.open = nextIsNew;
            }
            this._wasNew = nextIsNew;
            this._lastResId = nextId;
        });
    }

    _syncDrawer() {
        const el = this.rootRef.el;
        if (!el) {
            return;
        }
        const wrap = el.closest(".pmk-inv-cond-wrap") || el.closest(".pmk-inv-head");
        const drawer = wrap?.querySelector(".pmk-inv-cond-drawer");
        if (drawer) {
            drawer.classList.toggle("is-open", Boolean(this.state.open));
        }
    }

    _syncHeadToggle() {
        const el = this.rootRef.el;
        if (!el) {
            return;
        }
        const docTop = el.closest(".pmk-doc-top");
        if (!docTop) {
            return;
        }
        const titleH1 = docTop.querySelector(".oe_title.pmk-inv-title > h1");
        if (!titleH1) {
            return;
        }
        const isNew = Boolean(this.props.record?.isNew);
        const collapsed = !isNew && localStorage.getItem("pmk_inv_head_collapsed") === "1";
        docTop.classList.toggle("is-head-collapsed", collapsed);

        // 1. В заголовке (на месте бывшей кнопки) при свёрнутой шапке показываем контрагента
        const partnerRaw = this.props.record?.data?.partner_id;
        const partnerName = Array.isArray(partnerRaw)
            ? partnerRaw[1]
            : (partnerRaw && typeof partnerRaw === "object" ? (partnerRaw.display_name || partnerRaw[1] || "") : "");
        let partnerEl = titleH1.querySelector(".pmk-inv-title-partner");
        if (!partnerEl) {
            partnerEl = document.createElement("span");
            partnerEl.className = "pmk-inv-title-partner";
            titleH1.appendChild(partnerEl);
        }
        partnerEl.textContent = partnerName ? `· ${partnerName}` : "";
        partnerEl.title = partnerName || "";

        // Удаляем старую кнопку из h1, если оставалась
        const oldInH1 = titleH1.querySelector(".pmk-inv-head-toggle");
        if (oldInH1) {
            oldInH1.remove();
        }

        // 2. Нативная иконка-язычок по центру нижней границы шапки (без текста)
        let btn = docTop.querySelector(":scope > .pmk-inv-head-toggle");
        if (!btn) {
            btn = document.createElement("button");
            btn.type = "button";
            btn.className = "pmk-inv-head-toggle";
            btn.addEventListener("click", (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                const next = !docTop.classList.contains("is-head-collapsed");
                docTop.classList.toggle("is-head-collapsed", next);
                try {
                    localStorage.setItem("pmk_inv_head_collapsed", next ? "1" : "0");
                } catch {}
                this._renderHeadToggle(btn, next);
            });
            docTop.appendChild(btn);
        }
        this._renderHeadToggle(btn, collapsed);
    }

    _renderHeadToggle(btn, collapsed) {
        btn.title = collapsed ? "Развернуть шапку счёта" : "Свернуть шапку счёта";
        btn.innerHTML = collapsed
            ? '<i class="fa fa-chevron-down" aria-hidden="true"></i>'
            : '<i class="fa fa-chevron-up" aria-hidden="true"></i>';
    }

    toggle() {
        this.state.open = !this.state.open;
        this._syncDrawer();
    }

    get summaryItems() {
        const d = this.props.record?.data || {};
        const items = [];
        const req = (d.client_order_ref || "").trim();
        if (req) {
            items.push({ label: "Заявка", value: req });
        }
        const obj = (d.pmk_ms_object || "").trim();
        if (obj) {
            items.push({ label: "Объект", value: obj });
        }
        const lead = Number(d.pmk_lead_days || 0);
        if (lead > 0) {
            items.push({ label: "Срок", value: `${lead} р.д.` });
        }
        const pay = (d.pmk_payment_note || "").trim();
        if (pay) {
            items.push({ label: "Оплата", value: pay });
        } else if (d.payment_term_id) {
            const ptName = Array.isArray(d.payment_term_id)
                ? d.payment_term_id[1]
                : d.payment_term_id.display_name || "";
            if (ptName) {
                items.push({ label: "Оплата", value: ptName });
            }
        }
        const delCondRaw = d.pmk_delivery_cond_id;
        const delCondName = Array.isArray(delCondRaw) ? delCondRaw[1] : (delCondRaw?.display_name || "");
        const addr = (d.pmk_delivery_address || "").trim();
        const delVal = delCondName
            ? (addr && !delCondName.toLowerCase().includes(addr.toLowerCase()) ? `${delCondName} (${addr})` : delCondName)
            : (addr || "Самовывоз");
        items.push({
            label: "Доставка",
            value: delVal.length > 42 ? delVal.slice(0, 41) + "…" : delVal,
        });
        return items;
    }
}

registry.category("view_widgets").add("pmk_inv_cond_bar", {
    component: PmkInvoiceCondBar,
});
