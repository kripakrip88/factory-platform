/** @odoo-module **/
/**
 * Полноэкранный диалог рисования профиля доборки прямо из таблицы партии счёта.
 *
 * Раскладка 2 колонки (как в обычном калькуляторе доборки):
 *   • слева — штатный построитель DoborBuilder (pmk_calc) во всю высоту окна;
 *   • справа — панель параметров: выпадающий список шаблонов (pmk.dobor.template) +
 *     кнопка перехода в справочник «Шаблоны доборки» + сохранение нового шаблона,
 *     а ниже поля позиции (наименование, цвет, металл, длина планки, кол-во, цена)
 *     и блок «Результат» (развёртка, гибы).
 */
import { Component, onWillStart, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { DoborBuilder } from "@pmk_calc/js/dobor_builder";

let _cachedTemplates = null;

export function parseSnapshotStats(rawJson) {
    let snap = null;
    try {
        snap = JSON.parse(rawJson || "null");
    } catch {
        return { developed: 0, bends: 0, devExpr: "" };
    }
    if (!snap || typeof snap !== "object" || !Array.isArray(snap.segs) || !snap.segs.length) {
        return { developed: 0, bends: 0, devExpr: "" };
    }
    const lens = snap.segs
        .map((s) => Number(s?.len || 0))
        .filter((v) => Number.isFinite(v) && v > 0);
    if (!lens.length) {
        return { developed: 0, bends: 0, devExpr: "" };
    }
    const hemLen = Number(snap.hemLen ?? 15) || 15;
    const hems = (snap.hemLeft ? 1 : 0) + (snap.hemRight ? 1 : 0);
    const lock = snap.lock ? 1 : 0;
    const developed = Math.round((lens.reduce((a, b) => a + b, 0) + hems * hemLen + (lock ? 15 : 0)) * 10) / 10;
    const bends = Math.max(0, lens.length - 1) + hems + (lock ? 2 : 0);
    const fmt = (v) => (Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : String(Math.round(v * 10) / 10));
    const parts = lens.map(fmt);
    if (snap.hemLeft) parts.unshift(fmt(hemLen));
    if (snap.hemRight) parts.push(fmt(hemLen));
    if (lock) parts.push("15");
    const devExpr = parts.length > 1 ? parts.join("+") : parts[0];
    return { developed, bends, devExpr };
}

function snapshotFromDevExpr(devExpr) {
    const src = String(devExpr || "").trim().replace(/,/g, ".");
    if (!src) return "";
    const nums = src
        .split("+")
        .map((p) => Number(p.trim()))
        .filter((n) => Number.isFinite(n) && n > 0);
    if (!nums.length) return "";
    const segs = nums.map((len, idx) => ({ len, dir: (idx % 2) * 90 }));
    return JSON.stringify({
        start: { x: 180, y: 300 },
        segs,
        hemLeft: false,
        hemRight: false,
        hemLen: 15,
        hemLeftDir: 1,
        hemRightDir: -1,
        lock: false,
        paintOn: false,
        paintSide: 1,
    });
}

export class DoborSketchDialog extends Component {
    static template = "pmk_orders.DoborSketchDialog";
    static components = { Dialog, DoborBuilder };
    static props = {
        dialogTitle: { type: String, optional: true },
        initialSnapshot: { type: String, optional: true },
        initialDevExpr: { type: String, optional: true },
        title: { type: String, optional: true },
        coatingId: { type: String, optional: true },
        coatings: { type: Array, optional: true },
        sheetName: { type: String, optional: true },
        length: { type: String, optional: true },
        qty: { type: String, optional: true },
        priceUnit: { type: String, optional: true },
        onApply: Function,
        close: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");

        const startJson = this.props.initialSnapshot || snapshotFromDevExpr(this.props.initialDevExpr) || "";
        this._currentJson = startJson;

        this.state = useState({
            templates: _cachedTemplates || [],
            activeTemplateId: "",
            chosenTemplateName: "",
            builderKey: 1,
            stats: parseSnapshotStats(startJson),
            // Поля правой панели (синхронизируются обратно в строку партии по «Применить»)
            title: this.props.title || "",
            coatingId: this.props.coatingId || "",
            length: this.props.length || "2500",
            qty: this.props.qty || "1",
            priceUnit: this.props.priceUnit || "",
            savingTemplate: false,
        });

        this.virtualRecord = {
            data: {
                profile_snapshot_json: startJson,
                coating_hex: this._hexForCoating(this.state.coatingId),
            },
            update: (vals) => {
                if (vals && Object.prototype.hasOwnProperty.call(vals, "profile_snapshot_json")) {
                    this._currentJson = vals.profile_snapshot_json || "";
                    this.virtualRecord.data.profile_snapshot_json = this._currentJson;
                    this.state.stats = parseSnapshotStats(this._currentJson);
                }
            },
        };

        onWillStart(async () => {
            try {
                const list = await this.orm.call("pmk.dobor.template", "pmk_list_templates", []);
                _cachedTemplates = list || [];
                this.state.templates = _cachedTemplates;
            } catch {
                // ignore if unavailable
            }
        });
    }

    _hexForCoating(coatId) {
        const idNum = Number(coatId || 0);
        if (!idNum) return "";
        const found = (this.props.coatings || []).find((c) => c.id === idNum);
        return found?.color_hex || found?.hex || "";
    }

    onTemplateChange(ev) {
        const val = ev.target.value;
        this.state.activeTemplateId = val;
        if (!val) return;
        const tmpl = (this.state.templates || []).find((t) => String(t.id) === String(val));
        if (!tmpl) return;
        this._currentJson = tmpl.profile_snapshot_json || "";
        this.virtualRecord.data.profile_snapshot_json = this._currentJson;
        this.state.chosenTemplateName = tmpl.name;
        if (!String(this.state.title || "").trim()) {
            this.state.title = tmpl.name;
        }
        this.state.stats = parseSnapshotStats(this._currentJson);
        this.state.builderKey += 1;
    }

    onCoatingChange(ev) {
        this.state.coatingId = ev.target.value;
        this.virtualRecord.data.coating_hex = this._hexForCoating(this.state.coatingId);
        this.state.builderKey += 1;
    }

    async saveAsTemplate() {
        if (!this._currentJson || !this.state.stats.developed) {
            this.notification.add("Сначала нарисуйте хотя бы одну полку на эскизе.", { type: "warning" });
            return;
        }
        const name = String(this.state.title || "").trim() || `Профиль ${Math.round(this.state.stats.developed)} мм`;
        this.state.savingTemplate = true;
        try {
            const created = await this.orm.call("pmk.dobor.template", "pmk_save_template", [name, this._currentJson]);
            if (created) {
                const next = [...(this.state.templates || []), created];
                _cachedTemplates = next;
                this.state.templates = next;
                this.state.activeTemplateId = String(created.id);
                this.notification.add(`Шаблон «${created.name}» сохранён в справочник`, { type: "success" });
            }
        } catch {
            this.notification.add("Не удалось сохранить шаблон", { type: "danger" });
        } finally {
            this.state.savingTemplate = false;
        }
    }

    openTemplatesCatalog() {
        // Открываем справочник «Шаблоны доборки» в новой вкладке, чтобы не потерять текущий эскиз и партию
        window.open("/odoo/action-pmk_orders.action_pmk_dobor_templates", "_blank", "noopener");
    }

    onApply() {
        const stats = parseSnapshotStats(this._currentJson);
        this.props.onApply({
            snapshotJson: this._currentJson || "",
            developed: stats.developed,
            bends: stats.bends,
            devExpr: stats.devExpr,
            templateId: Number(this.state.activeTemplateId || 0) || 0,
            title: String(this.state.title || "").trim() || this.state.chosenTemplateName || "",
            coatingId: this.state.coatingId || "",
            length: String(this.state.length || "").trim(),
            qty: String(this.state.qty || "").trim(),
            priceUnit: String(this.state.priceUnit || "").trim(),
        });
        this.props.close();
    }
}
