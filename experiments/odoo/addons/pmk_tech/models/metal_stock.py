# -*- coding: utf-8 -*-
from odoo import api, fields, models


class PmkMetalStock(models.Model):
    _name = "pmk.metal.stock"
    _description = "Свои остатки и деловые обрезки металла"
    _order = "state asc, id desc"

    product_id = fields.Many2one("product.product", string="Материал", required=True, index=True)
    product_tmpl_id = fields.Many2one(
        related="product_id.product_tmpl_id",
        store=True,
        index=True,
    )
    stock_kind = fields.Selection(
        [("whole", "Целый лист / хлыст"), ("remnant", "Деловой обрезок")],
        string="Тип",
        default="remnant",
        required=True,
    )
    dimensions = fields.Char(
        string="Формат / размер",
        help="Например: 1250×2500 · Цинк, или обрезок 850×1250, или хлыст 4,2 м.",
    )
    qty = fields.Float(string="Кол-во", default=1.0, required=True)
    uom_id = fields.Many2one("uom.uom", string="Ед.")
    weight_kg = fields.Float(string="Вес, кг", digits=(10, 1))
    location_note = fields.Char(string="Место / стеллаж")
    source_order_id = fields.Many2one("sale.order", string="С заказа", ondelete="set null")
    reserved_po_id = fields.Many2one("purchase.order", string="Резерв под заявку", ondelete="set null", index=True)
    reserved_po_line_id = fields.Many2one("purchase.order.line", string="Строка заявки", ondelete="set null", index=True)
    state = fields.Selection(
        [
            ("available", "Свободен"),
            ("reserved", "Зарезервирован"),
            ("used", "Списан в работу"),
        ],
        string="Статус",
        default="available",
        required=True,
        index=True,
    )
    note = fields.Char(string="Комментарий")

    @api.onchange("product_id")
    def _onchange_product_id(self):
        if self.product_id and not self.uom_id:
            self.uom_id = self.product_id.uom_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("uom_id") and vals.get("product_id"):
                prod = self.env["product.product"].browse(vals["product_id"])
                if prod.uom_id:
                    vals["uom_id"] = prod.uom_id.id
        return super().create(vals_list)

    def action_mark_used(self):
        self.write({"state": "used"})

    def action_release(self):
        self.write({"state": "available", "reserved_po_id": False, "reserved_po_line_id": False})
