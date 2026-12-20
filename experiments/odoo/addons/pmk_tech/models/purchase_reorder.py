# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models
from odoo.exceptions import UserError

REORDER_REASONS = [
    ("defect_shop", "Брак цеха"),
    ("calc_error", "Ошибка расчёта"),
    ("defect_supplier", "Брак поставщика"),
    ("client_change", "Изменение от клиента"),
    ("shortage", "Нехватка при раскрое"),
]


class PurchaseOrderReorder(models.Model):
    _inherit = "purchase.order"

    pmk_parent_po_id = fields.Many2one(
        "purchase.order",
        string="Основная заявка",
        index=True,
        copy=False,
        ondelete="set null",
    )
    pmk_reorder_ids = fields.One2many(
        "purchase.order",
        "pmk_parent_po_id",
        string="Дозаказы",
    )
    pmk_reorder_reason = fields.Selection(
        REORDER_REASONS,
        string="Причина дозаказа",
        copy=False,
    )
    pmk_reorder_note = fields.Char(
        string="Комментарий дозаказа",
        copy=False,
    )
    pmk_reorder_count = fields.Integer(
        string="Кол-во дозаказов",
        compute="_compute_pmk_reorders",
        store=True,
    )
    pmk_reorder_total = fields.Monetary(
        string="Дозаказы",
        currency_field="currency_id",
        compute="_compute_pmk_reorders",
        store=True,
    )
    pmk_total_with_reorders = fields.Monetary(
        string="Итого с дозаказами",
        currency_field="currency_id",
        compute="_compute_pmk_reorders",
        store=True,
    )
    pmk_reorder_items_summary = fields.Char(
        string="Позиции",
        compute="_compute_pmk_reorder_items_summary",
    )

    @api.depends("amount_total", "pmk_reorder_ids.amount_total", "pmk_reorder_ids.state")
    def _compute_pmk_reorders(self):
        for po in self:
            active_reorders = po.pmk_reorder_ids.filtered(lambda r: r.state != "cancel")
            po.pmk_reorder_count = len(active_reorders)
            po.pmk_reorder_total = sum(active_reorders.mapped("amount_total"))
            po.pmk_total_with_reorders = (po.amount_total or 0.0) + po.pmk_reorder_total

    @api.depends("order_line.product_id", "order_line.product_qty", "order_line.product_uom_id", "order_line.pmk_format")
    def _compute_pmk_reorder_items_summary(self):
        for po in self:
            parts = []
            for line in po.order_line.filtered(lambda l: not l.display_type)[:3]:
                qty = line.product_qty
                qty_s = str(int(qty)) if qty == int(qty) else f"{qty:.2f}".rstrip("0").rstrip(".")
                uom_s = line.product_uom_id.name if line.product_uom_id else ""
                name = line.product_id.name if line.product_id else (line.name or "")
                fmt = f" ({line.pmk_format})" if line.pmk_format else ""
                parts.append(f"{name}{fmt} — {qty_s} {uom_s}".strip())
            if len(po.order_line.filtered(lambda l: not l.display_type)) > 3:
                parts.append("…")
            po.pmk_reorder_items_summary = "; ".join(parts)

    def action_open_reorder_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": f"Дозаказ к заявке {self.name}",
            "res_model": "pmk.po.reorder.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_parent_po_id": self.id,
                "default_partner_id": self.partner_id.id,
            },
        }


class PmkPoReorderWizard(models.TransientModel):
    _name = "pmk.po.reorder.wizard"
    _description = "Оформление дозаказа к заявке на металл"

    parent_po_id = fields.Many2one("purchase.order", string="Основная заявка", required=True, readonly=True)
    partner_id = fields.Many2one("res.partner", string="Поставщик", required=True)
    reason = fields.Selection(REORDER_REASONS, string="Причина дозаказа", required=True, default="defect_shop")
    source_line_id = fields.Many2one(
        "purchase.order.line",
        string="Скопировать из строки заявки",
        domain="[('order_id', '=', parent_po_id), ('display_type', '=', False)]",
    )
    product_id = fields.Many2one("product.product", string="Материал", required=True)
    pmk_format = fields.Char(string="Формат / раскрой")
    product_qty = fields.Float(string="Количество", default=1.0, required=True)
    product_uom_id = fields.Many2one("uom.uom", string="Ед.")
    price_unit = fields.Float(string="Цена за ед., ₽")
    note = fields.Char(string="Комментарий (детали / виновник)")

    @api.onchange("source_line_id")
    def _onchange_source_line_id(self):
        line = self.source_line_id
        if not line:
            return
        self.product_id = line.product_id
        raw_fmt = (line.pmk_format or "").strip()
        # Убираем количество листов/штук из начала формата («3 л. 1250×2500» -> «1250×2500»),
        # чтобы не спорило с полем «Количество» в дозаказе.
        clean_fmt = re.sub(r"^\d+(?:[.,]\d+)?\s*л\.\s*", "", raw_fmt)
        clean_fmt = re.sub(r"^\d+\s*шт\b\s*", "", clean_fmt)
        self.pmk_format = clean_fmt.strip(" ·—-")
        self.product_uom_id = line.product_uom_id
        self.price_unit = line.price_unit
        self.product_qty = 1.0

    @api.onchange("product_id")
    def _onchange_product_id(self):
        if self.product_id and not self.product_uom_id:
            self.product_uom_id = self.product_id.uom_id

    def action_create_reorder(self):
        self.ensure_one()
        if self.product_qty <= 0:
            raise UserError("Количество для дозаказа должно быть больше нуля.")
        parent = self.parent_po_id
        uom = self.product_uom_id or self.product_id.uom_id
        line_vals = {
            "product_id": self.product_id.id,
            "name": self.product_id.display_name,
            "product_qty": self.product_qty,
            "product_uom_id": uom.id,
            "price_unit": self.price_unit or 0.0,
            "pmk_format": self.pmk_format or "",
            "date_planned": fields.Datetime.now(),
        }
        po_vals = {
            "partner_id": self.partner_id.id,
            "pmk_parent_po_id": parent.id,
            "pmk_reorder_reason": self.reason,
            "pmk_reorder_note": self.note or "",
            "origin": f"Дозаказ к {parent.name}",
            "pmk_tech_spec_id": parent.pmk_tech_spec_id.id if parent.pmk_tech_spec_id else False,
            "pmk_sale_order_id": parent.pmk_sale_order_id.id if parent.pmk_sale_order_id else False,
            "pmk_deal_id": parent.pmk_deal_id.id if parent.pmk_deal_id else False,
            "pmk_task_id": parent.pmk_task_id.id if parent.pmk_task_id else False,
            "order_line": [(0, 0, line_vals)],
        }
        reorder = self.env["purchase.order"].create(po_vals)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": f"Создан дозаказ {reorder.name}",
                "message": f"Привязан к заявке {parent.name} ({dict(REORDER_REASONS).get(self.reason, '')}).",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
