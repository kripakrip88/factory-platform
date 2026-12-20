# -*- coding: utf-8 -*-
"""Датированные справочники тарифов гибки и покраски (по аналогии с pmk.laser.tariff).

Версионность по датам (date_from / date_to + кнопка «Новая версия»):
пересмотр тарифов не ломает старые счета и сметы.
"""
from datetime import timedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError

DEFAULT_BEND_SEED = (
    # (thickness_mm, price_per_bend, price_per_m, note)
    (0.5,  50.0,  70.0,  "Тонкий лист (водосточка, доборка)"),
    (0.7,  55.0,  75.0,  ""),
    (1.0,  65.0,  85.0,  ""),
    (1.5,  75.0,  95.0,  ""),
    (2.0,  90.0, 110.0,  ""),
    (3.0, 110.0, 140.0,  ""),
    (4.0, 140.0, 180.0,  ""),
    (5.0, 180.0, 230.0,  ""),
    (6.0, 220.0, 290.0,  ""),
    (8.0, 320.0, 420.0,  ""),
    (10.0, 450.0, 600.0, ""),
    (12.0, 600.0, 800.0, ""),
)

PAINT_KINDS = [
    ("powder", "Порошковая покраска"),
    ("enamel", "Эмаль / грунт-эмаль"),
]

DEFAULT_PAINT_SEED = (
    # (paint_kind, name, price_per_sqm, min_price_unit, note)
    ("powder", "Порошковая покраска (стандарт RAL)",     650.0, 120.0, "1 слой полиэфирной порошковой краски"),
    ("powder", "Порошковая покраска (муар / металлик)",  800.0, 150.0, "Спецэффект, муар, шагрень, металлик"),
    ("powder", "Порошковая покраска (цинкогрунт + RAL)", 950.0, 180.0, "2 слоя: антикоррозионный грунт + RAL"),
    ("enamel", "Грунт-эмаль 3-в-1 (1 слой)",             450.0,  90.0, "Кисть / краскопульт, 1 слой"),
    ("enamel", "Грунт-эмаль 3-в-1 (2 слоя)",             700.0, 130.0, "2 слоя с межслойной сушкой"),
    ("enamel", "Эмаль ПФ-115 по грунту ГФ-021",          600.0, 110.0, "Грунт + эмаль"),
)


class BendTariff(models.Model):
    _name = "pmk.bend.tariff"
    _description = "Тарифы гибки"
    _order = "date_from desc, id desc"

    name = fields.Char(
        "Название", required=True,
        default=lambda self: "Тарифы гибки от %s" % fields.Date.context_today(self).strftime("%d.%m.%Y"),
    )
    date_from = fields.Date("Действует с", required=True, default=fields.Date.context_today)
    date_to = fields.Date("по", help="Пусто — действует до следующей версии.")
    active = fields.Boolean("Активна", default=True)
    default_setup_fee = fields.Float("Наладка по умолчанию, ₽", digits=(10, 2), default=0.0)
    note = fields.Text("Заметка")
    line_ids = fields.One2many("pmk.bend.tariff.line", "tariff_id", string="Тарифы по толщинам", copy=True)

    @api.onchange("date_from")
    def _onchange_date_from_name(self):
        if self.date_from and (not self.name or self.name.startswith("Тарифы гибки")):
            self.name = "Тарифы гибки от %s" % self.date_from.strftime("%d.%m.%Y")

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for rec in self:
            if rec.date_to and rec.date_from and rec.date_to < rec.date_from:
                raise ValidationError(_("Дата «по» раньше, чем «Действует с»."))

    @api.model
    def _get_current(self, day=None):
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
                "name": "Тарифы гибки от 01.01.2026",
                "date_from": "2026-01-01",
                "default_setup_fee": 0.0,
                "line_ids": [
                    Command.create({
                        "thickness_mm": t,
                        "price_per_bend": pb,
                        "price_per_m": pm,
                        "note": note or False,
                    })
                    for t, pb, pm, note in DEFAULT_BEND_SEED
                ],
            })
        return rec

    def _rates_for(self, thickness_mm):
        """→ (price_per_bend, price_per_m) для толщины мм (или ближайшей)."""
        self.ensure_one()
        if not self.line_ids:
            return 0.0, 0.0
        target = float(thickness_mm or 2.0)
        best = min(self.line_ids, key=lambda l: abs((l.thickness_mm or 0.0) - target))
        return float(best.price_per_bend or 0.0), float(best.price_per_m or 0.0)

    def action_new_version(self):
        self.ensure_one()
        today = fields.Date.context_today(self)
        if self.date_from and self.date_from < today and not self.date_to:
            self.date_to = today - timedelta(days=1)
        copy_rec = self.copy({
            "name": "Тарифы гибки от %s" % today.strftime("%d.%m.%Y"),
            "date_from": today,
            "date_to": False,
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": "pmk.bend.tariff",
            "res_id": copy_rec.id,
            "view_mode": "form",
            "target": "current",
        }


class BendTariffLine(models.Model):
    _name = "pmk.bend.tariff.line"
    _description = "Строка тарифа гибки"
    _order = "thickness_mm, id"

    tariff_id = fields.Many2one("pmk.bend.tariff", "Тариф", required=True, ondelete="cascade")
    thickness_mm = fields.Float("Толщина, мм", digits=(6, 2), required=True)
    price_per_bend = fields.Float("₽ / 1 гиб", digits=(10, 2), default=0.0)
    price_per_m = fields.Float("₽ / пог. м гиба", digits=(10, 2), default=0.0)
    note = fields.Char("Комментарий")


class PaintTariff(models.Model):
    _name = "pmk.paint.tariff"
    _description = "Тарифы покраски"
    _order = "date_from desc, id desc"

    name = fields.Char(
        "Название", required=True,
        default=lambda self: "Тарифы покраски от %s" % fields.Date.context_today(self).strftime("%d.%m.%Y"),
    )
    date_from = fields.Date("Действует с", required=True, default=fields.Date.context_today)
    date_to = fields.Date("по", help="Пусто — действует до следующей версии.")
    active = fields.Boolean("Активна", default=True)
    default_setup_fee = fields.Float(
        "Перенастройка / редкий цвет, ₽", digits=(10, 2), default=0.0,
        help="Базовая доплата за смену цвета или закупку нестандартного порошка (можно менять в мастере).",
    )
    note = fields.Text("Заметка")
    line_ids = fields.One2many("pmk.paint.tariff.line", "tariff_id", string="Тарифы покраски", copy=True)

    @api.onchange("date_from")
    def _onchange_date_from_name(self):
        if self.date_from and (not self.name or self.name.startswith("Тарифы покраски")):
            self.name = "Тарифы покраски от %s" % self.date_from.strftime("%d.%m.%Y")

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for rec in self:
            if rec.date_to and rec.date_from and rec.date_to < rec.date_from:
                raise ValidationError(_("Дата «по» раньше, чем «Действует с»."))

    @api.model
    def _get_current(self, day=None):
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
                "name": "Тарифы покраски от 01.01.2026",
                "date_from": "2026-01-01",
                "default_setup_fee": 0.0,
                "line_ids": [
                    Command.create({
                        "paint_kind": pk,
                        "name": nm,
                        "price_per_sqm": psqm,
                        "min_price_unit": munit,
                        "note": note or False,
                    })
                    for pk, nm, psqm, munit, note in DEFAULT_PAINT_SEED
                ],
            })
        return rec

    def action_new_version(self):
        self.ensure_one()
        today = fields.Date.context_today(self)
        if self.date_from and self.date_from < today and not self.date_to:
            self.date_to = today - timedelta(days=1)
        copy_rec = self.copy({
            "name": "Тарифы покраски от %s" % today.strftime("%d.%m.%Y"),
            "date_from": today,
            "date_to": False,
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": "pmk.paint.tariff",
            "res_id": copy_rec.id,
            "view_mode": "form",
            "target": "current",
        }


class PaintTariffLine(models.Model):
    _name = "pmk.paint.tariff.line"
    _description = "Строка тарифа покраски"
    _order = "paint_kind desc, id"

    tariff_id = fields.Many2one("pmk.paint.tariff", "Тариф", required=True, ondelete="cascade")
    paint_kind = fields.Selection(PAINT_KINDS, "Тип покраски", required=True, default="powder")
    name = fields.Char("Вариант покрытия", required=True)
    price_per_sqm = fields.Float("₽ / м²", digits=(10, 2), default=0.0)
    min_price_unit = fields.Float("Мин. ₽ / шт", digits=(10, 2), default=0.0)
    note = fields.Char("Комментарий")
