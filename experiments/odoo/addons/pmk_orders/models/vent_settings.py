# -*- coding: utf-8 -*-
"""Нормативы зонтов вентиляционных (2026-12-11).

Хранит геометрию и ссылки на материалы Номенклатуры (а не захардкоженные цены!):
  • материал лапки (по умолчанию Лист гладкий 3 мм — цена всегда из актуальных прайсов);
  • ширина (30 мм), длина заготовки (400 мм) и запас на раскрой (0%);
  • клёпка (ссылка на Номенклатуру — когда появится прайс, учтётся сама);
  • коэффициент наценки по умолчанию (если > 0, подставляется в окне подбора).
"""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class VentSettings(models.Model):
    _name = "pmk.vent.settings"
    _description = "Нормативы зонтов вентиляционных"
    _order = "date_from desc, id desc"

    name = fields.Char("Название", required=True, default="Нормативы зонтов вентиляционных")
    date_from = fields.Date(
        "Действует с", required=True, default=fields.Date.context_today,
        help="С какой даты применяется эта версия нормативов. Старые расчёты используют версию на дату документа.",
    )
    date_to = fields.Date(
        "по",
        help="Пусто — действует до следующей версии.",
    )
    active = fields.Boolean("Активна", default=True)
    note = fields.Text("Заметка")

    lapka_sheet_id = fields.Many2one(
        "pmk.metal.sheet", "Материал лапки",
        default=lambda self: self._default_lapka_sheet(),
        help="Лист из справочника Номенклатуры — цена берётся из актуальных прайсов автоматически.",
    )
    lapka_width_mm = fields.Float("Ширина лапки, мм", digits=(8, 1), default=30.0)
    lapka_length_mm = fields.Float("Длина заготовки лапки, мм", digits=(8, 1), default=400.0)
    lapka_waste_pct = fields.Float(
        "Запас на раскрой лапок, %", digits=(5, 1), default=0.0,
        help="Дополнительный запас металла на отход/раскрой (0 — без запаса).",
    )

    klepka_product_id = fields.Many2one(
        "product.template", "Клёпка (номенклатура)",
        help="Необязательно: когда заведёте заклёпки в Номенклатуру с ценой поставщика, "
             "их стоимость начнёт учитываться автоматически.",
    )

    default_markup_coef = fields.Float(
        "Коэффициент наценки по умолчанию", digits=(6, 2), default=3.2,
        help="Если > 0 (например, 3,2), будет сразу подставляться в окне подбора зонтов.",
    )

    # Живой расчёт стоимости и массы 1 лапки прямо в карточке настроек
    lapka_area_m2 = fields.Float("Площадь 1 лапки, м²", digits=(10, 4), compute="_compute_lapka_preview")
    lapka_mass_kg = fields.Float("Масса 1 лапки, кг", digits=(10, 3), compute="_compute_lapka_preview")
    lapka_cost = fields.Float("Себестоимость 1 лапки, ₽", digits=(10, 2), compute="_compute_lapka_preview")

    def _default_lapka_sheet(self):
        return self.env["pmk.metal.sheet"].search(
            [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", 3.0)], limit=1
        ).id

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for rec in self:
            if rec.date_to and rec.date_from and rec.date_to < rec.date_from:
                raise ValidationError(_("Дата «по» раньше, чем «Действует с»."))

    @api.model
    def _get_current(self, day=None):
        """Версия нормативов, действующая на дату day (по умолчанию сегодня).
        Если несколько подходят — с самым поздним date_from. Если day раньше всех — самая ранняя."""
        day = fields.Date.to_date(day) if day else fields.Date.context_today(self)
        sudo = self.sudo()
        rec = sudo.search([
            ("active", "=", True),
            ("date_from", "<=", day),
            "|", ("date_to", "=", False), ("date_to", ">=", day),
        ], order="date_from desc, id desc", limit=1)
        if not rec:
            rec = sudo.search([("active", "=", True)], order="date_from asc, id asc", limit=1)
        if not rec:
            rec = sudo.create({
                "name": "Нормативы зонтов вентиляционных",
                "date_from": "2026-01-01",
                "lapka_sheet_id": self._default_lapka_sheet(),
                "lapka_width_mm": 30.0,
                "lapka_length_mm": 400.0,
                "lapka_waste_pct": 0.0,
            })
        return rec

    def action_new_version(self):
        """Создать новую датированную версию нормативов с сегодняшней даты,
        закрыв предыдущую вчерашним днём (старые документы останутся на старой версии)."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        new_from = today
        if self.date_from and self.date_from < today and not self.date_to:
            self.date_to = today - timedelta(days=1)
        elif self.date_from and self.date_from >= today:
            new_from = self.date_from + timedelta(days=1)
        new_rec = self.copy({
            "name": "%s (с %s)" % (
                (self.name or "Нормативы зонтов").split(" (с ")[0],
                new_from.strftime("%d.%m.%Y"),
            ),
            "date_from": new_from,
            "date_to": False,
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Нормативы зонтов"),
            "res_model": "pmk.vent.settings",
            "res_id": new_rec.id,
            "view_mode": "form",
            "views": [[False, "form"]],
        }

    def _lapka_metrics(self, day=None):
        """→ (area_m2, mass_kg, cost_rub) для ОДНОЙ лапки на дату day."""
        self.ensure_one()
        w = self.lapka_width_mm or 0.0
        l = self.lapka_length_mm or 0.0
        if w <= 0 or l <= 0:
            return 0.0, 0.0, 0.0
        factor = 1.0 + (self.lapka_waste_pct or 0.0) / 100.0
        area_m2 = (w * l / 1_000_000.0) * factor
        sheet = self.lapka_sheet_id
        if not sheet:
            return area_m2, 0.0, 0.0
        mass_kg = area_m2 * (sheet.mass_per_sqm or 0.0)
        tmpl = sheet.product_tmpl_id
        cost = 0.0
        if tmpl:
            day = day or fields.Date.context_today(self)
            seller = tmpl._pmk_find_seller(day)
            if seller:
                if tmpl._pmk_is_sqm():
                    cost = area_m2 * seller.price_discounted
                else:
                    per_unit = sheet._pmk_mass_per_unit(tmpl)
                    if per_unit:
                        cost = mass_kg * (seller.price_discounted / per_unit)
        return area_m2, mass_kg, cost

    def _klepka_unit_cost(self, day=None):
        self.ensure_one()
        tmpl = self.klepka_product_id
        if not tmpl:
            return 0.0
        day = day or fields.Date.context_today(self)
        seller = tmpl._pmk_find_seller(day)
        return seller.price_discounted if seller else 0.0

    @api.depends("lapka_sheet_id", "lapka_width_mm", "lapka_length_mm", "lapka_waste_pct", "date_from", "date_to")
    def _compute_lapka_preview(self):
        today = fields.Date.context_today(self)
        for rec in self:
            ref_day = rec.date_to if (rec.date_to and rec.date_to < today) else today
            area, mass, cost = rec._lapka_metrics(ref_day)
            rec.lapka_area_m2 = round(area, 4)
            rec.lapka_mass_kg = round(mass, 3)
            rec.lapka_cost = round(cost, 2)
