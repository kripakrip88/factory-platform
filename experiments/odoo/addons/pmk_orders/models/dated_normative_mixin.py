# -*- coding: utf-8 -*-
"""Общий миксин датированных нормативов и общие утилиты калькуляторов (2026-12-12).

Снимает копипасту из справочников нормативов (vent_settings, laser_tariff, fence_settings,
ebk_settings и будущих водосточки/свай) и калькуляторов подбора:
  • pmk.dated.normative.mixin — версионность по датам (date_from / date_to),
    автоназвание по date_from, _get_current(day) и кнопка action_new_version();
  • ceil_rub, order_day, default_coating, sheet_price_sqm, profile_price_per_m.
"""
import math
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


def ceil_rub(val):
    """Округлить цену в рублях вверх до целого рубля (0 для <= 0)."""
    return float(math.ceil(val)) if val and val > 0 else 0.0


def order_day(wizard):
    """Дата счёта (или сегодня), на которую берутся прайсы металла и нормативы."""
    order_id = wizard.env.context.get("default_order_id")
    order = wizard.order_id or (
        wizard.env["sale.order"].browse(order_id) if order_id else wizard.env["sale.order"]
    )
    return (
        fields.Date.to_date(order.date_order)
        if order and order.date_order
        else fields.Date.context_today(wizard)
    )


def default_coating(env, preferred_ral=None):
    """Покрытие по умолчанию: сначала preferred_ral, затем первый избранный цвет."""
    Coating = env["pmk.dobor.coating"]
    if preferred_ral:
        rec = Coating.search([("ral_code", "=", preferred_ral)], limit=1)
        if rec:
            return rec.id
    rec = Coating.search([("is_favorite", "=", True)], limit=1) or Coating.search([], limit=1)
    return rec.id


def sheet_price_sqm(sheet, day, steel=None, fallback_kg=0.0):
    """Цена листа за 1 м² (₽) и масса м² (кг/м²) на дату day с учётом стали."""
    if not sheet:
        mps = 0.0
        return 0.0, mps
    mps = sheet.mass_per_sqm or ((sheet.thickness_mm or 0.0) * 7.85)
    tmpl = sheet.product_tmpl_id
    if tmpl:
        grade = steel if steel and steel != "Ст3" else None
        seller = tmpl._pmk_find_seller(day, grade=grade)
        if not seller and grade:
            seller = tmpl._pmk_find_seller(day)
        if seller and seller.price_discounted:
            if tmpl._pmk_is_sqm():
                return seller.price_discounted, mps
            per_unit = sheet._pmk_mass_per_unit(tmpl)
            if per_unit:
                return mps * (seller.price_discounted / per_unit), mps
    if fallback_kg and mps:
        return mps * fallback_kg, mps
    return 0.0, mps


def profile_price_per_m(profile, day, fallback_mass=0.0, fallback_kg=0.0):
    """Цена 1 п.м. профиля/трубы (₽) и масса 1 п.м. (кг/м) на дату day."""
    mpm = (profile.mass_per_meter if profile and profile.mass_per_meter else fallback_mass)
    if profile and profile.product_tmpl_id:
        tmpl = profile.product_tmpl_id
        seller = tmpl._pmk_find_seller(day)
        if seller and seller.price_discounted:
            per_unit = profile._pmk_mass_per_unit(tmpl) if hasattr(profile, "_pmk_mass_per_unit") else 0.0
            if per_unit:
                return mpm * (seller.price_discounted / per_unit), mpm
            uom_name = (tmpl.uom_id.name or "").lower()
            if "т" in uom_name and "шт" not in uom_name:
                return mpm * (seller.price_discounted / 1000.0), mpm
            if "кг" in uom_name:
                return mpm * seller.price_discounted, mpm
            if "м" in uom_name:
                return seller.price_discounted, mpm
    if fallback_kg and mpm:
        return mpm * fallback_kg, mpm
    return 0.0, mpm


class DatedNormativeMixin(models.AbstractModel):
    _name = "pmk.dated.normative.mixin"
    _description = "Миксин датированных нормативов (версионность по датам)"
    _order = "date_from desc, id desc"

    # Переопределяется в наследниках для автоназвания и заголовка окна
    _normative_title_prefix = "Нормативы"

    name = fields.Char(
        "Название", required=True,
        default=lambda self: "%s от %s" % (
            self._normative_title_prefix,
            fields.Date.context_today(self).strftime("%d.%m.%Y"),
        ),
    )
    date_from = fields.Date(
        "Действует с", required=True, default=fields.Date.context_today,
        help="С какой даты применяется эта версия нормативов.",
    )
    date_to = fields.Date("по", help="Пусто — действует до следующей версии.")
    active = fields.Boolean("Активна", default=True)
    note = fields.Text("Заметка")

    @api.onchange("date_from")
    def _onchange_date_from_name(self):
        prefix = self._normative_title_prefix
        if self.date_from and (not self.name or self.name.startswith(prefix)):
            self.name = "%s от %s" % (prefix, self.date_from.strftime("%d.%m.%Y"))

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for rec in self:
            if rec.date_to and rec.date_from and rec.date_to < rec.date_from:
                raise ValidationError(_("Дата «по» раньше, чем «Действует с»."))

    @api.model
    def _default_initial_vals(self):
        """Значения для автосоздания первой версии нормативов, если таблица пуста."""
        return {
            "name": "%s от 01.01.2026" % self._normative_title_prefix,
            "date_from": fields.Date.to_date("2026-01-01"),
        }

    @api.model
    def _get_current(self, day=None):
        """Действующая версия нормативов на дату day."""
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
            rec = sudo.create(self._default_initial_vals())
        return rec

    def action_new_version(self):
        """Создать новую версию нормативов с сегодняшней даты (прежнюю закрыть вчера)."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        new_from = today
        if self.date_from and self.date_from < today and not self.date_to:
            self.date_to = today - timedelta(days=1)
        elif self.date_from and self.date_from >= today:
            new_from = self.date_from + timedelta(days=1)
        copy_rec = self.copy({
            "name": "%s от %s" % (self._normative_title_prefix, new_from.strftime("%d.%m.%Y")),
            "date_from": new_from,
            "date_to": False,
        })
        return {
            "type": "ir.actions.act_window",
            "name": self._normative_title_prefix,
            "res_model": self._name,
            "res_id": copy_rec.id,
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "current",
        }
