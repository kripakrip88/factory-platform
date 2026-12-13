/** @odoo-module **/
/**
 * Инженерная SVG-иконка категории в строках счёта покупателю (2026-12-13).
 * По клику на иконку открывается быстрый выбор категории изделия (pmk_prod_type)
 * с мгновенным сохранением в карточке номенклатуры через прямой RPC
 * (без rec.update/onchange, чтобы не вызывать валидацию обязательных полей счёта).
 */
import { Component, useState, onWillUnmount } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

export const PMK_PROD_TYPE_OPTIONS = [
    { key: "zk", label: "Закладная деталь" },
    { key: "bolt", label: "Фундаментный болт" },
    { key: "ebk", label: "Элементы безопасности кровли (ЭБК)" },
    { key: "dobor", label: "Доборный элемент" },
    { key: "vent", label: "Зонт вентиляционный" },
    { key: "gutter", label: "Водосточная система" },
    { key: "fence3d", label: "Забор 3D и ограждения" },
    { key: "pile", label: "Винтовая свая" },
    { key: "plate", label: "Пластина / лазерная резка" },
    { key: "kolodec", label: "Изделие колодца (ТПР)" },
    { key: "metal", label: "Металлоконструкции (общее)" },
    { key: "service", label: "Услуга (доставка, монтаж)" },
];

const TITLES = Object.fromEntries(PMK_PROD_TYPE_OPTIONS.map((o) => [o.key, o.label]));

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

export class LineIconField extends Component {
    static template = "pmk_orders.LineIconField";
    static props = { ...standardFieldProps };

    setup() {
        this.orm = useService("orm");
        this.state = useState({ open: false, top: 0, left: 0, overrideKey: null, overrideTmpl: null });
        this._onOutside = (ev) => {
            if (!ev.target.closest(".pmk-icon-picker-menu") && !ev.target.closest(".pmk-pi-badge--clickable")) {
                this.close();
            }
        };
        this._onKey = (ev) => {
            if (ev.key === "Escape") {
                this.close();
            }
        };
        onWillUnmount(() => this._unbind());
    }

    get options() {
        return PMK_PROD_TYPE_OPTIONS;
    }

    get _currentTmplId() {
        const d = this.props.record.data;
        return _extractId(d.product_template_id) || _extractId(d.product_id) || this.props.record.resId || null;
    }

    get key() {
        if (this.state.overrideKey && this.state.overrideTmpl === this._currentTmplId) {
            return this.state.overrideKey;
        }
        return this.props.record.data.pmk_prod_type || this.props.record.data[this.props.name] || "";
    }

    get canEdit() {
        const d = this.props.record.data;
        if (!d.product_template_id && !d.product_id) {
            return false;
        }
        // У типовых позиций калькуляторов и строк из расчёта категория жёстко привязана к шаблону
        if (d.pmk_has_picker || d.pmk_from_spec) {
            return false;
        }
        const parent = this.props.record.evalContext?.parent;
        if (parent && (["cancel", "sent"].includes(parent.state) || parent.locked)) {
            return false;
        }
        return true;
    }

    get title() {
        const base = TITLES[this.key] || "Изделие";
        return this.canEdit ? `${base} — нажмите, чтобы сменить категорию` : base;
    }

    _bind() {
        document.addEventListener("mousedown", this._onOutside, true);
        document.addEventListener("keydown", this._onKey, true);
    }

    _unbind() {
        document.removeEventListener("mousedown", this._onOutside, true);
        document.removeEventListener("keydown", this._onKey, true);
    }

    close() {
        if (this.state.open) {
            this.state.open = false;
            this._unbind();
        }
    }

    onToggle(ev) {
        if (!this.canEdit) {
            return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        if (this.state.open) {
            this.close();
            return;
        }
        const rect = ev.currentTarget.getBoundingClientRect();
        const menuHeight = 370;
        const spaceBelow = window.innerHeight - rect.bottom;
        const top = spaceBelow < menuHeight && rect.top > menuHeight
            ? Math.max(8, rect.top - menuHeight - 4)
            : rect.bottom + 4;
        this.state.top = Math.round(top);
        this.state.left = Math.round(Math.min(rect.left, window.innerWidth - 300));
        this.state.open = true;
        this._bind();
    }

    async onSelect(opt, ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.close();
        const rec = this.props.record;
        const tmplId = _extractId(rec.data.product_template_id);
        const prodId = _extractId(rec.data.product_id);
        const lineId = rec.resId || false;
        this.state.overrideKey = opt.key;
        this.state.overrideTmpl = this._currentTmplId;
        try {
            await this.orm.call("sale.order.line", "pmk_set_product_meta", [], {
                line_id: lineId,
                tmpl_id: tmplId,
                prod_id: prodId,
                prod_type: opt.key,
            });
        } catch (_e) {
            // Откатываем локальное состояние при сетевой ошибке
            this.state.overrideKey = null;
        }
    }
}

registry.category("fields").add("pmk_line_icon", {
    component: LineIconField,
    supportedTypes: ["char"],
});
