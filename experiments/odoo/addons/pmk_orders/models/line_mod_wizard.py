# -*- coding: utf-8 -*-
"""Мастер «Модификация позиций» в счёте покупателю (покраска + гибка).

Применяется к отмеченным квадратиками строкам счёта:
  • Покраска (порошковая / эмаль) из датированного справочника pmk.paint.tariff;
  • Гибка (по числу гибов / по длине / фикс) из справочника pmk.bend.tariff;
  • Стоимость включается в цену позиции, но базовая цена и полная разбивка
    (база / гибка / покраска / цвет RAL) сохраняются в строке счёта для
    будущего редактора печатной формы и сметы изготовления.
"""
import json
import math
from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .mod_tariffs import PAINT_KINDS


def _ceil_rub(val):
    return float(math.ceil(val)) if val and val > 0 else 0.0


def _fmt_money(val):
    return ("{:,.2f}".format(float(val or 0.0))).replace(",", "\u00a0").replace(".", ",")


class LineModificationWizard(models.TransientModel):
    _name = "pmk.line.mod.wizard"
    _description = "Модификация позиций счёта (покраска, гибка)"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_ids = fields.Many2many("sale.order.line", string="Выбранные позиции")
    selected_count = fields.Integer("Выбрано позиций", compute="_compute_selected_count")

    # ── Блок 1: Покраска ──────────────────────────────────────────────────
    add_paint = fields.Boolean("Добавить покраску", default=True)
    paint_tariff_id = fields.Many2one("pmk.paint.tariff", "Справочник покраски")
    paint_kind = fields.Selection(PAINT_KINDS, "Тип покраски", default="powder")
    paint_tariff_line_id = fields.Many2one(
        "pmk.paint.tariff.line", "Вариант покрытия",
        domain="[('tariff_id', '=', paint_tariff_id), ('paint_kind', '=', paint_kind)]",
    )
    paint_ral = fields.Char("Цвет RAL", placeholder="Напр.: RAL 7016, RAL 9005 муар")
    paint_mode = fields.Selection([
        ("sqm", "По площади (м²/шт × ₽/м²)"),
        ("fixed", "Фикс за 1 шт (₽/шт)"),
    ], "Способ расчёта покраски", default="sqm")
    paint_area_sqm = fields.Float("Площадь 1 шт, м²", digits=(8, 3), default=0.5)
    paint_price_sqm = fields.Float("Ставка, ₽/м²", digits=(10, 2), default=650.0)
    paint_min_unit = fields.Float("Мин. за 1 шт, ₽", digits=(10, 2), default=0.0)
    paint_fixed_unit = fields.Float("Покраска за 1 шт, ₽", digits=(10, 2), default=250.0)
    paint_setup_fee = fields.Float(
        "Перенастройка / краска под заказ, ₽", digits=(10, 2), default=0.0,
        help="Разовая сумма за смену цвета или закупку редкого порошка — распределится пропорционально по выбранным штукам.",
    )

    # ── Блок 2: Гибка ─────────────────────────────────────────────────────
    add_bend = fields.Boolean("Добавить гибку", default=False)
    bend_tariff_id = fields.Many2one("pmk.bend.tariff", "Справочник гибки")
    bend_thickness_mm = fields.Float("Толщина листа, мм", digits=(6, 2), default=2.0)
    bend_mode = fields.Selection([
        ("per_bend", "По числу гибов (гибов × ₽/гиб)"),
        ("per_m", "По длине гиба (гибов × длина × ₽/м)"),
        ("fixed", "Фикс за 1 шт (₽/шт)"),
    ], "Способ расчёта гибки", default="per_bend")
    bend_qty = fields.Integer("Гибов на 1 шт", default=1)
    bend_length_m = fields.Float("Длина 1 гиба, м", digits=(8, 3), default=1.0)
    bend_rate = fields.Float("Ставка гибки, ₽", digits=(10, 2), default=90.0)
    bend_fixed_unit = fields.Float("Гибка за 1 шт, ₽", digits=(10, 2), default=150.0)
    bend_setup_fee = fields.Float("Наладка гибки, ₽", digits=(10, 2), default=0.0)

    # ── Предпросмотр разбивки сметы ───────────────────────────────────────
    preview_html = fields.Html("Предпросмотр расчёта (разбивка сметы)", compute="_compute_preview", sanitize=False)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        order_id = self.env.context.get("default_order_id")
        day = None
        if order_id:
            order = self.env["sale.order"].browse(order_id)
            day = order.date_order.date() if order.date_order else None
        paint_t = self.env["pmk.paint.tariff"]._get_current(day)
        bend_t = self.env["pmk.bend.tariff"]._get_current(day)
        if paint_t:
            res["paint_tariff_id"] = paint_t.id
            res["paint_setup_fee"] = paint_t.default_setup_fee or 0.0
            first_pl = paint_t.line_ids.filtered(lambda l: l.paint_kind == "powder")[:1] or paint_t.line_ids[:1]
            if first_pl:
                res["paint_tariff_line_id"] = first_pl.id
                res["paint_price_sqm"] = first_pl.price_per_sqm or 0.0
                res["paint_min_unit"] = first_pl.min_price_unit or 0.0
        if bend_t:
            res["bend_tariff_id"] = bend_t.id
            res["bend_setup_fee"] = bend_t.default_setup_fee or 0.0
            pb, _pm = bend_t._rates_for(res.get("bend_thickness_mm", 2.0))
            if pb:
                res["bend_rate"] = pb
        return res

    @api.depends("line_ids")
    def _compute_selected_count(self):
        for w in self:
            w.selected_count = len(w.line_ids)

    @api.onchange("paint_kind", "paint_tariff_id")
    def _onchange_paint_kind(self):
        if self.paint_tariff_id:
            match = self.paint_tariff_id.line_ids.filtered(lambda l: l.paint_kind == self.paint_kind)[:1]
            if match:
                self.paint_tariff_line_id = match
                self.paint_price_sqm = match.price_per_sqm or 0.0
                self.paint_min_unit = match.min_price_unit or 0.0

    @api.onchange("paint_tariff_line_id")
    def _onchange_paint_tariff_line(self):
        if self.paint_tariff_line_id:
            self.paint_price_sqm = self.paint_tariff_line_id.price_per_sqm or 0.0
            self.paint_min_unit = self.paint_tariff_line_id.min_price_unit or 0.0

    @api.onchange("bend_tariff_id", "bend_thickness_mm", "bend_mode")
    def _onchange_bend_tariff(self):
        if self.bend_tariff_id and self.bend_mode in ("per_bend", "per_m"):
            pb, pm = self.bend_tariff_id._rates_for(self.bend_thickness_mm or 2.0)
            self.bend_rate = pm if self.bend_mode == "per_m" else pb

    def _calc_per_unit(self):
        """Вернуть (paint_unit, bend_unit) с учётом распределения разовой наладки."""
        self.ensure_one()
        total_qty = sum(max(0.0, l.product_uom_qty or 0.0) for l in self.line_ids) or 1.0

        paint_u = 0.0
        if self.add_paint:
            if self.paint_mode == "fixed":
                paint_u = float(self.paint_fixed_unit or 0.0)
            else:
                raw = float(self.paint_area_sqm or 0.0) * float(self.paint_price_sqm or 0.0)
                paint_u = max(raw, float(self.paint_min_unit or 0.0))
            if self.paint_setup_fee:
                paint_u += float(self.paint_setup_fee) / total_qty
            paint_u = _ceil_rub(paint_u)

        bend_u = 0.0
        if self.add_bend:
            if self.bend_mode == "fixed":
                bend_u = float(self.bend_fixed_unit or 0.0)
            elif self.bend_mode == "per_m":
                bend_u = max(1, int(self.bend_qty or 1)) * float(self.bend_length_m or 0.0) * float(self.bend_rate or 0.0)
            else:
                bend_u = max(1, int(self.bend_qty or 1)) * float(self.bend_rate or 0.0)
            if self.bend_setup_fee:
                bend_u += float(self.bend_setup_fee) / total_qty
            bend_u = _ceil_rub(bend_u)

        return paint_u, bend_u

    def _mod_suffix(self):
        self.ensure_one()
        parts = []
        if self.add_bend:
            q = max(1, int(self.bend_qty or 1))
            parts.append("гибка %d г." % q if self.bend_mode != "fixed" else "гибка")
        if self.add_paint:
            kind_lbl = "порошк." if self.paint_kind == "powder" else "эмаль"
            ral = (self.paint_ral or "").strip()
            parts.append(("%s %s" % (kind_lbl, ral)).strip())
        return (" (%s)" % "; ".join(parts)) if parts else ""

    @api.depends(
        "line_ids", "add_paint", "paint_kind", "paint_ral", "paint_mode",
        "paint_area_sqm", "paint_price_sqm", "paint_min_unit", "paint_fixed_unit", "paint_setup_fee",
        "add_bend", "bend_thickness_mm", "bend_mode", "bend_qty", "bend_length_m",
        "bend_rate", "bend_fixed_unit", "bend_setup_fee",
    )
    def _compute_preview(self):
        for w in self:
            if not w.line_ids:
                w.preview_html = Markup('<div class="text-muted">Нет выбранных позиций.</div>')
                continue
            paint_u, bend_u = w._calc_per_unit()
            rows_html = []
            tot_base = tot_bend = tot_paint = tot_final = 0.0
            for l in w.line_ids:
                qty = l.product_uom_qty or 0.0
                base_u = l.pmk_mod_base_price if l.pmk_mod_json else (l.price_unit or 0.0)
                base_name = l.pmk_mod_base_name if l.pmk_mod_json else (l.name or "")
                final_u = base_u + bend_u + paint_u
                tot_base += base_u * qty
                tot_bend += bend_u * qty
                tot_paint += paint_u * qty
                tot_final += final_u * qty
                rows_html.append(Markup(
                    '<tr>'
                    '<td style="padding:6px 8px;">%s</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;">%g</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;">%s</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;color:#0f5132;">%s</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;color:#084298;">%s</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;font-weight:600;">%s</td>'
                    '<td style="padding:6px 8px;text-align:right;white-space:nowrap;font-weight:600;">%s</td>'
                    '</tr>'
                ) % (
                    escape(base_name),
                    qty,
                    _fmt_money(base_u),
                    ("+ " + _fmt_money(bend_u)) if bend_u else "—",
                    ("+ " + _fmt_money(paint_u)) if paint_u else "—",
                    _fmt_money(final_u),
                    _fmt_money(final_u * qty),
                ))
            w.preview_html = Markup(
                '<table class="table table-sm table-bordered mb-0" style="font-size:12.5px;">'
                '<thead style="background:#f8f9fa;">'
                '<tr>'
                '<th style="padding:6px 8px;">Позиция</th>'
                '<th style="padding:6px 8px;text-align:right;">Кол-во</th>'
                '<th style="padding:6px 8px;text-align:right;">База, ₽</th>'
                '<th style="padding:6px 8px;text-align:right;">+ Гибка, ₽</th>'
                '<th style="padding:6px 8px;text-align:right;">+ Покраска, ₽</th>'
                '<th style="padding:6px 8px;text-align:right;">Итого / шт</th>'
                '<th style="padding:6px 8px;text-align:right;">Сумма, ₽</th>'
                '</tr>'
                '</thead>'
                '<tbody>%s</tbody>'
                '<tfoot style="background:#f8f9fa;font-weight:600;">'
                '<tr>'
                '<td colspan="2" style="padding:6px 8px;">Итого по выбранным</td>'
                '<td style="padding:6px 8px;text-align:right;">%s</td>'
                '<td style="padding:6px 8px;text-align:right;color:#0f5132;">%s</td>'
                '<td style="padding:6px 8px;text-align:right;color:#084298;">%s</td>'
                '<td style="padding:6px 8px;"></td>'
                '<td style="padding:6px 8px;text-align:right;">%s ₽</td>'
                '</tr>'
                '</tfoot>'
                '</table>'
            ) % (
                Markup("").join(rows_html),
                _fmt_money(tot_base),
                ("+ " + _fmt_money(tot_bend)) if tot_bend else "—",
                ("+ " + _fmt_money(tot_paint)) if tot_paint else "—",
                _fmt_money(tot_final),
            )

    def action_apply(self):
        self.ensure_one()
        if not self.line_ids:
            raise UserError(_("Не выбрано ни одной позиции."))
        if not self.add_paint and not self.add_bend:
            raise UserError(_("Включите хотя бы одну модификацию — покраску или гибку."))

        paint_u, bend_u = self._calc_per_unit()
        suffix = self._mod_suffix()
        payload = {}
        if self.add_paint:
            payload["paint"] = {
                "kind": self.paint_kind,
                "variant": self.paint_tariff_line_id.name if self.paint_tariff_line_id else "",
                "ral": (self.paint_ral or "").strip(),
                "mode": self.paint_mode,
                "area_sqm": self.paint_area_sqm if self.paint_mode == "sqm" else 0.0,
                "price_sqm": self.paint_price_sqm if self.paint_mode == "sqm" else 0.0,
                "setup_fee": self.paint_setup_fee or 0.0,
                "unit_price": paint_u,
            }
        if self.add_bend:
            payload["bend"] = {
                "thickness_mm": self.bend_thickness_mm or 0.0,
                "mode": self.bend_mode,
                "qty": self.bend_qty if self.bend_mode != "fixed" else 0,
                "length_m": self.bend_length_m if self.bend_mode == "per_m" else 0.0,
                "rate": self.bend_rate if self.bend_mode != "fixed" else 0.0,
                "setup_fee": self.bend_setup_fee or 0.0,
                "unit_price": bend_u,
            }
        mod_json = json.dumps(payload, ensure_ascii=False)

        for l in self.line_ids:
            base_price = l.pmk_mod_base_price if l.pmk_mod_json else (l.price_unit or 0.0)
            base_name = l.pmk_mod_base_name if l.pmk_mod_json else (l.name or "")
            l.sudo().with_context(pmk_orders_skip_spec_sync=True).write({
                "pmk_mod_base_price": base_price,
                "pmk_mod_base_name": base_name,
                "pmk_mod_paint_unit": paint_u,
                "pmk_mod_bend_unit": bend_u,
                "pmk_mod_json": mod_json,
                "name": (base_name + suffix).strip(),
                "price_unit": base_price + bend_u + paint_u,
                "pmk_mod_selected": False,
            })
        return {"type": "ir.actions.act_window_close"}

    def action_reset(self):
        self.ensure_one()
        for l in self.line_ids:
            vals = {"pmk_mod_selected": False}
            if l.pmk_mod_json:
                vals.update({
                    "price_unit": l.pmk_mod_base_price,
                    "name": l.pmk_mod_base_name or l.name,
                    "pmk_mod_paint_unit": 0.0,
                    "pmk_mod_bend_unit": 0.0,
                    "pmk_mod_json": False,
                })
            l.sudo().with_context(pmk_orders_skip_spec_sync=True).write(vals)
        return {"type": "ir.actions.act_window_close"}

    def action_open_paint_tariff(self):
        self.ensure_one()
        t = self.paint_tariff_id or self.env["pmk.paint.tariff"]._get_current()
        return {
            "type": "ir.actions.act_window",
            "name": _("Тарифы покраски"),
            "res_model": "pmk.paint.tariff",
            "res_id": t.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_open_bend_tariff(self):
        self.ensure_one()
        t = self.bend_tariff_id or self.env["pmk.bend.tariff"]._get_current()
        return {
            "type": "ir.actions.act_window",
            "name": _("Тарифы гибки"),
            "res_model": "pmk.bend.tariff",
            "res_id": t.id,
            "view_mode": "form",
            "target": "new",
        }
