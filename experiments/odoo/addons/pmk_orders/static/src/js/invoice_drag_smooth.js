/** @odoo-module **/
/**
 * Плавный drag-and-drop строк таблицы (счёт, расчёт и др., 2026-12-11).
 *
 * Во время перетягивания вешает класс `pmk-table-dragging` на <table> и <body>:
 *   • отключает выделение текста и CSS-переходы на строках;
 *   • отключает pointer-events на содержимом ячеек (события не «цепляются» за textarea/кнопки);
 *   • фиксирует высоту перетаскиваемой строки и чётко подсвечивает место вставки.
 */
import { patch } from "@web/core/utils/patch";
import { ListRenderer } from "@web/views/list/list_renderer";

patch(ListRenderer.prototype, {
    sortStart(params) {
        const res = super.sortStart(...arguments);
        const table = this.tableRef?.el;
        if (table) {
            table.classList.add("pmk-table-dragging");
        }
        document.body.classList.add("pmk-row-dragging");
        return res;
    },

    sortStop(params) {
        const table = this.tableRef?.el;
        if (table) {
            table.classList.remove("pmk-table-dragging");
        }
        document.body.classList.remove("pmk-row-dragging");
        return super.sortStop(...arguments);
    },
});
