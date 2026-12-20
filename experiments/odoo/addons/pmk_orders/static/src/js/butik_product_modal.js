/** @odoo-module **/
/**
 * Модальный Excel-калькулятор Бутика для одной позиции счёта (по клику на 🧮)
 * и встроенный редактор одной позиции при раскрытии строки на вкладке «Расчёт».
 *
 * Наследует PmkKonstrGrid (@pmk_butik/js/konstr_grid) — один в один та же
 * Excel-таблица с распознаванием шифров («уг 50х5мм 1000мм 10шт»,
 * «лист 4 200х300 4шт», «болт м20х100 8шт», «гф21 60мкм»), вставкой Ctrl+V
 * из Excel, подбором цен металла из прайсов и расчётом цены клиенту — без
 * вкладок Прокат / Лист / Метизы / Покрытие.
 */

import { Component, useEffect, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { PmkKonstrGrid } from "@pmk_butik/js/konstr_grid";

export class PmkSingleProductButikGrid extends PmkKonstrGrid {
    static template = "pmk_butik.KonstrGrid";
    static props = {
        ...PmkKonstrGrid.props,
        productId: { type: Number, optional: true },
        onChanged: { type: Function, optional: true },
    };

    setup() {
        super.setup();
        // Всегда Excel-таблица Бутика (без переключения в старый редактор «Подробно»).
        this.view = useState({ mode: "table" });
    }

    get pKey() {
        return this.props.productId ? `p${this.props.productId}` : null;
    }

    get rows() {
        const all = super.rows;
        const pKey = this.pKey;
        if (!pKey) {
            return all;
        }
        return all.filter((r) => r.id === pKey || r.parent === pKey);
    }

    async refreshHead() {
        if (this.props.onChanged) {
            await this.props.onChanged();
        }
    }

    async load(resId = this.specId) {
        await super.load(resId);
        // Если у изделия ещё нет ни одной детали — сразу добавляем пустую строку
        // и ставим курсор в «Наименование», чтобы можно было сразу печатать шифр.
        const pKey = this.pKey;
        if (this.alive() && pKey && this.state.data?.can_write && this.rows.length === 1) {
            await this.call("butik_save_row", [false, { after_id: pKey }]);
            if (this.alive() && this.rows.length >= 2) {
                this.focusCell(1, "name");
            }
        }
    }

    async addRow() {
        this.releaseFocus();
        const afterId = this.selRow?.id || this.rows[this.rows.length - 1]?.id || this.pKey || false;
        await this.call("butik_save_row", [false, { after_id: afterId }]);
        this.focusCell(Math.min(this.state.sel.row + 1, this.rows.length - 1), "name");
    }
}

/**
 * Общая Excel-таблица Бутика для вкладки «Расчёт» внутри счёта:
 * показывает ВСЕ позиции счёта (конструкции, закладные, болты, вентзонты, доборку)
 * в едином формате Бутика; позиции, добавленные из калькуляторов (row.locked),
 * открываются в режиме только просмотр 🔒.
 */
export class PmkUnifiedCalcButikGrid extends PmkKonstrGrid {
    static template = "pmk_orders.UnifiedCalcButikGrid";
    static props = {
        ...PmkKonstrGrid.props,
        onChanged: { type: Function, optional: true },
        onRefreshPrices: { type: Function, optional: true },
        refreshing: { type: Boolean, optional: true },
        reloadSeq: { type: Number, optional: true },
    };

    setup() {
        super.setup();
        useEffect(
            (seq) => {
                if (seq && this.specId) {
                    this.load(this.specId);
                }
            },
            () => [this.props.reloadSeq]
        );
        let savedWidths = {};
        try {
            savedWidths = JSON.parse(window.localStorage.getItem("pmk_calc_col_widths_v1") || "{}") || {};
        } catch {
            savedWidths = {};
        }
        this.view = useState({
            mode: "table",
            showUnits: window.localStorage.getItem("pmk_calc_show_units") === "1",
            colWidths: savedWidths,
        });
    }

    static DEFAULT_COL_WIDTHS = {
        pos: 110,
        name: null,
        width: 82,
        length_mm: 82,
        qty: 68,
        total_qty: 64,
        grade: 88,
        weight_1: 82,
        mass: 96,
        metal: 96,
        metal_ton: 96,
    };

    colStyle(key) {
        const w = this.view.colWidths[key] ?? PmkUnifiedCalcButikGrid.DEFAULT_COL_WIDTHS[key];
        return w ? `width:${w}px` : "";
    }

    startColResize(key, ev) {
        const th = ev.currentTarget?.closest("th");
        if (!th) return;
        const startX = ev.clientX;
        const startW = th.getBoundingClientRect().width;
        const minW = key === "name" ? 140 : 48;
        const handle = ev.currentTarget;
        handle.classList.add("is-resizing");
        document.body.style.cursor = "col-resize";
        document.body.style.userSelect = "none";

        const onMove = (moveEv) => {
            const nextW = Math.max(minW, Math.round(startW + (moveEv.clientX - startX)));
            this.view.colWidths[key] = nextW;
        };
        const onUp = () => {
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
            handle.classList.remove("is-resizing");
            document.body.style.cursor = "";
            document.body.style.userSelect = "";
            try {
                window.localStorage.setItem("pmk_calc_col_widths_v1", JSON.stringify(this.view.colWidths));
            } catch {
                // ignore storage errors
            }
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
    }

    resetColWidths() {
        for (const k of Object.keys(this.view.colWidths)) {
            delete this.view.colWidths[k];
        }
        try {
            window.localStorage.removeItem("pmk_calc_col_widths_v1");
        } catch {
            // ignore
        }
    }

    toggleUnits() {
        this.view.showUnits = !this.view.showUnits;
        try {
            window.localStorage.setItem("pmk_calc_show_units", this.view.showUnits ? "1" : "0");
        } catch {
            // ignore storage errors
        }
    }

    onRowDragStart(row, ev) {
        const res = super.onRowDragStart(row, ev);
        try {
            if (ev?.dataTransfer) {
                const ghost = document.createElement("div");
                ghost.className = "pmk-xl-drag-ghost";
                const title = (row.name || row.pos || "Строка").toString().slice(0, 60);
                const weight = row.weight_total ? ` · ${this.kg(row.weight_total)} кг` : "";
                ghost.textContent = `${row.pos ? row.pos + " · " : ""}${title}${weight}`;
                document.body.appendChild(ghost);
                ev.dataTransfer.setDragImage(ghost, 20, 16);
                window.requestAnimationFrame(() => ghost.remove());
            }
            ev?.currentTarget?.classList?.add("pmk-xl-dragging");
        } catch {
            // ignore drag image errors
        }
        return res;
    }

    onRowDragEnd(row, ev) {
        ev?.currentTarget?.classList?.remove("pmk-xl-dragging");
        return super.onRowDragEnd(row, ev);
    }

    async load(resId = this.specId) {
        if (!resId) {
            this.state.loading = false;
            return;
        }
        this.state.loading = true;
        const data = await this.orm.call("pmk.metal.spec", "pmk_calc_unified_rows", [[resId]]);
        if (this.alive()) {
            this.state.data = data;
            this.state.loading = false;
        }
    }

    async _call(method, args = []) {
        if (!this.specId) {
            return;
        }
        this.state.busy = true;
        try {
            const realMethod = this.method(method);
            const data = await this.orm.call(
                "pmk.metal.spec",
                "pmk_calc_unified_call",
                [[this.specId], realMethod, args]
            );
            if (this.alive() && data) {
                this.state.data = data;
                this.state.savedAt = new Date().toLocaleTimeString("ru-RU", {
                    hour: "2-digit",
                    minute: "2-digit",
                });
                await this.refreshHead();
            }
        } finally {
            if (this.alive()) {
                this.state.busy = false;
            }
        }
    }

    async refreshHead() {
        if (this.props.onChanged) {
            await this.props.onChanged();
        }
    }

    async commit(row, col, ev) {
        if (row?.locked) {
            return;
        }
        // В единой таблице Расчёта ручная цена за тонну сохраняется и пересчитывается сразу
        if (col === "metal_ton" && row?.kind === "detail") {
            const raw = (ev?.target?.value ?? "").trim();
            delete this.drafts[`${row.id}:${col}`];
            await this.call("konstr_save_row", [row.id, { metal_ton: raw }]);
            return;
        }
        return super.commit(row, col, ev);
    }

    async addRow() {
        if (this.selRow?.locked) {
            this.notification.add(
                "Позиции из калькуляторов нельзя редактировать вручную — выберите обычную конструкцию или нажмите «+ Изделие».",
                { type: "warning" }
            );
            return;
        }
        return super.addRow();
    }

    async duplicate() {
        if (this.selRow?.locked) {
            return;
        }
        return super.duplicate();
    }

    async remove() {
        if (this.selRow?.locked) {
            return;
        }
        return super.remove();
    }

    get activeRowIndex() {
        return this.state.sel?.row ?? -1;
    }

    get activeColName() {
        return this.state.sel?.col || "";
    }

    get detailCount() {
        return (this.rows || []).filter((r) => r.kind !== "product").length;
    }

    get clientTotal() {
        let sum = 0;
        for (const r of this.rows || []) {
            if (r.kind === "product") {
                const qty = Number(r.product_qty || 0);
                const price = Number(r.price || 0);
                if (qty && price) {
                    sum += qty * price;
                }
            }
        }
        return Math.round(sum);
    }

    get activeCellInfo() {
        const idx = this.activeRowIndex;
        const col = this.activeColName;
        const row = idx >= 0 ? this.rows[idx] : null;
        if (!row || !col) {
            return {
                addr: "—",
                locked: false,
                text: "Кликните по любой ячейке · стрелки ↑↓←→ работают по всей таблице",
            };
        }
        const colLetters = {
            pos: "A",
            name: "B",
            width: "C",
            length_mm: "D",
            qty: "E",
            product_qty: "E",
            grade: "G",
            mass: "I",
            metal_ton: "K",
            price_ton: "L",
            price: "M",
        };
        const colNames = {
            pos: "№ поз.",
            name: "Наименование",
            width: "Ширина, мм",
            length_mm: "Длина, мм",
            qty: "На 1 шт",
            product_qty: "Кол-во изделий",
            grade: "Марка",
            mass: "Вес всего, кг",
            metal_ton: "Металл, ₽/т",
            price_ton: "Клиенту, ₽/т",
            price: "Клиенту, ₽/шт",
        };
        const raw = this.val(row, col);
        const displayVal = raw !== undefined && raw !== null && raw !== "" ? String(raw) : "—";
        const extra = col === "name" && row.label ? ` · ${row.label}` : ` · ${colNames[col] || col}`;
        return {
            addr: `${colLetters[col] || "X"}${idx + 1}`,
            locked: Boolean(row.locked),
            text: `${displayVal}${extra}`,
        };
    }
}

export class PmkButikProductDialog extends Component {
    static template = "pmk_orders.ButikProductDialog";
    static components = { Dialog, PmkSingleProductButikGrid };
    static props = {
        specId: Number,
        productId: Number,
        title: { type: String, optional: true },
        close: Function,
    };

    setup() {
        this.mockRecord = {
            resId: this.props.specId,
            isDirty: async () => false,
        };
    }

    onDone() {
        this.props.close();
    }
}

registry.category("actions").add("pmk_open_butik_product_modal", (env, action) => {
    const params = action?.params || {};
    if (!params.spec_id || !params.product_id) {
        return;
    }
    env.services.dialog.add(
        PmkButikProductDialog,
        {
            specId: params.spec_id,
            productId: params.product_id,
            title: params.title || "Калькулятор позиции",
        },
        {
            onClose: () => {
                // После закрытия калькулятора обновляем счёт (цены, вес, светофор 🧮).
                env.services.action.doAction({
                    type: "ir.actions.client",
                    tag: "soft_reload",
                });
            },
        }
    );
});
