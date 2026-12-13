/** @odoo-module **/
/**
 * Быстрый ввод строк счёта покупателю (2026-12-13):
 *   1. Номенклатура → Количество → Цена (без перескока по Enter в «Описание»).
 *   2. В раскрываемом блоке «☰» рядом с описанием — выбор категории изделия
 *      (pmk_prod_type) и ввод номера РД / чертежа (pmk_doc_ref) через прямой RPC
 *      (без rec.update/onchange, чтобы не вызывать валидацию обязательных полей).
 */

import { useState } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { getActiveHotkey } from "@web/core/hotkeys/hotkey_service";
import { ProductNameAndDescriptionField } from "@product/product_name_and_description/product_name_and_description";
import { SaleOrderLineProductField } from "@sale/js/sale_product_field";
import { PMK_PROD_TYPE_OPTIONS } from "./line_icon_field";

function _extractId(val) {
    if (!val) {
        return false;
    }
    if (Array.isArray(val)) {
        return val[0] || false;
    }
    if (typeof val === "object") {
        return val.id || false;
    }
    return typeof val === "number" ? val : false;
}

function _focusCellInput(row, fieldName) {
    if (!row) {
        return false;
    }
    const td = row.querySelector(`td[name="${fieldName}"]`);
    if (!td) {
        return false;
    }
    const input = td.querySelector("input:not([type='hidden']):not([readonly]):not([disabled])");
    if (input) {
        input.focus();
        if (typeof input.select === "function") {
            input.select();
        }
        return true;
    }
    td.click();
    requestAnimationFrame(() => {
        const inp2 = td.querySelector("input:not([type='hidden']):not([readonly]):not([disabled])");
        if (inp2) {
            inp2.focus();
            if (typeof inp2.select === "function") {
                inp2.select();
            }
        }
    });
    return true;
}

patch(ProductNameAndDescriptionField.prototype, {
    setup() {
        super.setup();
        this.pmkOrm = useService("orm");
        this.pmkMeta = useState({ prodType: null, docRef: null });
    },

    get pmkProdTypeOptions() {
        return PMK_PROD_TYPE_OPTIONS;
    },

    get isPmkInvoiceMetaVisible() {
        if (this.props.record?.resModel !== "sale.order.line" || this.props.readonly) {
            return false;
        }
        if (this.isSectionOrSubSection || this.isNote?.()) {
            return false;
        }
        const hasProduct = Boolean(
            this.props.record.data.product_template_id || this.props.record.data.product_id
        );
        return hasProduct && Boolean(this.labelVisibility?.value || this.label);
    },

    get pmkProdType() {
        return this.pmkMeta.prodType !== null
            ? this.pmkMeta.prodType
            : (this.props.record?.data?.pmk_prod_type || "");
    },

    get pmkDocRef() {
        return this.pmkMeta.docRef !== null
            ? this.pmkMeta.docRef
            : (this.props.record?.data?.pmk_doc_ref || "");
    },

    async onPmkProdTypeChange(ev) {
        const val = ev.target.value || false;
        this.pmkMeta.prodType = val || "";
        const rec = this.props.record;
        try {
            await this.pmkOrm.call("sale.order.line", "pmk_set_product_meta", [], {
                line_id: rec.resId || false,
                tmpl_id: _extractId(rec.data.product_template_id),
                prod_id: _extractId(rec.data.product_id),
                prod_type: val,
            });
        } catch (_e) {
            // тихо игнорируем
        }
    },

    async onPmkDocRefChange(ev) {
        const val = (ev.target.value || "").trim() || false;
        this.pmkMeta.docRef = val || "";
        const rec = this.props.record;
        try {
            await this.pmkOrm.call("sale.order.line", "pmk_set_product_meta", [], {
                line_id: rec.resId || false,
                tmpl_id: _extractId(rec.data.product_template_id),
                prod_id: _extractId(rec.data.product_id),
                doc_ref: val,
            });
        } catch (_e) {
            // тихо игнорируем
        }
    },

    get m2oProps() {
        const props = super.m2oProps;
        const origUpdate = props.update;
        if (!origUpdate) {
            return props;
        }
        return {
            ...props,
            update: async (value) => {
                const isInvoiceLine = Boolean(value && this.props.record?.resModel === "sale.order.line");
                const row = isInvoiceLine
                    ? this.__owl__?.bdom?.el?.closest?.(".o_pmk_invoice_form tr.o_data_row")
                    : null;
                let typedQty = null;
                let qtyInput = null;
                const onQtyInput = (ev) => {
                    typedQty = ev.target.value;
                };
                if (row && !document.querySelector(".modal.show")) {
                    // Мгновенный перенос фокуса в «Количество» без ожидания onchange.
                    requestAnimationFrame(() => {
                        if (document.querySelector(".modal.show")) {
                            return;
                        }
                        if (_focusCellInput(row, "product_uom_qty")) {
                            qtyInput = row.querySelector('td[name="product_uom_qty"] input');
                            if (qtyInput) {
                                qtyInput.addEventListener("input", onQtyInput);
                            }
                        }
                    });
                }
                const res = await origUpdate(value);
                if (qtyInput) {
                    qtyInput.removeEventListener("input", onQtyInput);
                }
                if (row && !document.querySelector(".modal.show")) {
                    requestAnimationFrame(() => {
                        if (document.querySelector(".modal.show")) {
                            return;
                        }
                        const liveQtyInput = row.querySelector('td[name="product_uom_qty"] input');
                        if (typedQty !== null && liveQtyInput && liveQtyInput.value !== typedQty) {
                            liveQtyInput.value = typedQty;
                            liveQtyInput.dispatchEvent(new Event("input", { bubbles: true }));
                            liveQtyInput.dispatchEvent(new Event("change", { bubbles: true }));
                        }
                        const active = document.activeElement;
                        const inQtyOrPrice = active && row.contains(active) && (
                            active.closest('td[name="product_uom_qty"]')
                            || active.closest('td[name="price_unit"]')
                        );
                        if (!inQtyOrPrice) {
                            _focusCellInput(row, "product_uom_qty");
                        }
                    });
                }
                return res;
            },
        };
    },

    onM2oInputKeydown(ev) {
        const row = ev.target?.closest?.(".o_pmk_invoice_form tr.o_data_row");
        if (row && !this.isSectionOrSubSection && !this.isNote?.()) {
            const hotkey = getActiveHotkey(ev);
            const dropdownOpen = Boolean(document.querySelector(".o-autocomplete--dropdown-menu"));
            if (hotkey === "enter" && !dropdownOpen && this.productName) {
                ev.stopPropagation();
                ev.preventDefault();
                _focusCellInput(row, "product_uom_qty");
                return;
            }
            if (hotkey === "tab" && !ev.shiftKey && !dropdownOpen && !this.label && !this.labelVisibility?.value) {
                ev.stopPropagation();
                ev.preventDefault();
                _focusCellInput(row, "product_uom_qty");
                return;
            }
        }
        return super.onM2oInputKeydown(ev);
    },
});

// Убираем лишний сетевой цикл get_single_product_variant, если серверный
// @api.onchange('product_template_id') уже проставил единственный product_id.
patch(SaleOrderLineProductField.prototype, {
    async _onProductTemplateUpdate() {
        const rec = this.props.record;
        if (
            rec?.resModel === "sale.order.line"
            && !this.isCombo
            && !this.isConfigurableTemplate
            && rec.data.product_id?.id
        ) {
            this._onProductUpdate();
            return;
        }
        return super._onProductTemplateUpdate();
    },
});

// Enter в поле «Количество» → сразу «Цена» (внутри строк счёта покупателю).
document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" || ev.shiftKey || ev.ctrlKey || ev.metaKey || ev.altKey) {
        return;
    }
    const target = ev.target;
    if (!target || target.tagName !== "INPUT") {
        return;
    }
    const qtyTd = target.closest('.o_pmk_invoice_form .o_field_one2many[name="order_line"] td[name="product_uom_qty"]');
    if (!qtyTd) {
        return;
    }
    const row = qtyTd.closest("tr.o_data_row");
    if (!row) {
        return;
    }
    ev.preventDefault();
    ev.stopPropagation();
    _focusCellInput(row, "price_unit");
}, true);
