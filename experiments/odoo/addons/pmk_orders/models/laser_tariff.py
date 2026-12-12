# -*- coding: utf-8 -*-
"""Справочник нормативов (тарифов) цен лазерной резки (2026-12-11).

Хранит цены за 1 пог. м реза и 1 пробивку (прокол) в разрезе толщин листа.
Поддерживает версионность по датам (date_from / date_to + кнопка «Новая версия»),
как в «Нормативах зонтов»: пересмотр тарифов не меняет старые расчёты и счета.
"""
import json
from datetime import timedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError

DEFAULT_LASER_THICKNESSES = (
    1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0,
)


class LaserTariff(models.Model):
    _name = "pmk.laser.tariff"
    _description = "Тарифы лазерной резки"
    _order = "date_from desc, id desc"

    name = fields.Char(
        "Название", required=True,
        default=lambda self: "Тарифы лазерной резки от %s" % fields.Date.context_today(self).strftime("%d.%m.%Y"),
    )
    date_from = fields.Date(
        "Действует с", required=True, default=fields.Date.context_today,
        help="С какой даты действует эта версия тарифов. Старые документы используют тариф на дату счёта.",
    )
    date_to = fields.Date(
        "по",
        help="Пусто — действует до следующей версии.",
    )
    active = fields.Boolean("Активна", default=True)
    default_metal_coef = fields.Float(
        "Коэф. на металл (при резке)", digits=(6, 2), default=1.0,
        help="Множитель к себестоимости листа в режиме «По резу и проколам» "
             "(1,0 — металл по себестоимости + резка и пробивка; 0 — давальческий лист).",
    )
    default_weight_coef = fields.Float(
        "Коэф. по весу (по умолчанию)", digits=(6, 2), default=0.0,
        help="Если > 0, сразу подставляется при выборе расчёта «По весу (с коэф.)».",
    )
    note = fields.Text("Заметка")
    line_ids = fields.One2many(
        "pmk.laser.tariff.line", "tariff_id", string="Тарифы по толщинам", copy=True,
    )
    lines_json = fields.Text(
        "Таблица тарифов (JSON)",
        compute="_compute_lines_json",
        inverse="_inverse_lines_json",
    )

    @api.depends("line_ids", "line_ids.thickness_mm", "line_ids.price_per_m",
                 "line_ids.price_per_pierce", "line_ids.note")
    def _compute_lines_json(self):
        for rec in self:
            rows = [
                {
                    "id": l.id if isinstance(l.id, int) else 0,
                    "thickness_mm": l.thickness_mm or 0.0,
                    "price_per_m": l.price_per_m or 0.0,
                    "price_per_pierce": l.price_per_pierce or 0.0,
                    "note": l.note or "",
                }
                for l in rec.line_ids.sorted(key=lambda x: (x.thickness_mm or 0.0, x.id or 0))
            ]
            rec.lines_json = json.dumps(rows, ensure_ascii=False)

    def _inverse_lines_json(self):
        for rec in self:
            try:
                rows = json.loads(rec.lines_json or "[]")
            except Exception:
                rows = []
            existing = {l.id: l for l in rec.line_ids}
            seen_ids = set()
            cmds = []
            for r in rows or []:
                thick = float(r.get("thickness_mm") or 0.0)
                if thick <= 0:
                    continue
                vals = {
                    "thickness_mm": thick,
                    "price_per_m": float(r.get("price_per_m") or 0.0),
                    "price_per_pierce": float(r.get("price_per_pierce") or 0.0),
                    "note": (r.get("note") or "").strip() or False,
                }
                rid = int(r.get("id") or 0)
                if rid and rid in existing:
                    seen_ids.add(rid)
                    cmds.append(Command.update(rid, vals))
                else:
                    cmds.append(Command.create(vals))
            for lid in existing:
                if lid not in seen_ids:
                    cmds.append(Command.delete(lid))
            rec.line_ids = cmds

    @api.onchange("date_from")
    def _onchange_date_from_name(self):
        if self.date_from and (not self.name or self.name.startswith("Тарифы лазерной резки")):
            self.name = "Тарифы лазерной резки от %s" % self.date_from.strftime("%d.%m.%Y")

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for rec in self:
            if rec.date_to and rec.date_from and rec.date_to < rec.date_from:
                raise ValidationError(_("Дата «по» раньше, чем «Действует с»."))

    @api.model
    def _get_current(self, day=None):
        """Действующая версия тарифов на дату day (по умолчанию сегодня)."""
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
                "name": "Тарифы лазерной резки от 01.01.2026",
                "date_from": "2026-01-01",
                "default_metal_coef": 1.0,
                "default_weight_coef": 0.0,
                "line_ids": [
                    Command.create({
                        "thickness_mm": t,
                        "price_per_m": 0.0,
                        "price_per_pierce": 0.0,
                    })
                    for t in DEFAULT_LASER_THICKNESSES
                ],
            })
        return rec

    def _rates_for(self, thickness_mm):
        """→ (price_per_m, price_per_pierce) для заданной толщины мм."""
        self.ensure_one()
        if not thickness_mm:
            return 0.0, 0.0
        target = float(thickness_mm)
        for line in self.line_ids:
            if abs((line.thickness_mm or 0.0) - target) < 0.01:
                return float(line.price_per_m or 0.0), float(line.price_per_pierce or 0.0)
        return 0.0, 0.0

    def action_new_version(self):
        """Создать новую датированную версию тарифов с сегодняшней даты,
        закрыв предыдущую вчерашним днём."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        new_from = today
        if self.date_from and self.date_from < today and not self.date_to:
            self.date_to = today - timedelta(days=1)
        elif self.date_from and self.date_from >= today:
            new_from = self.date_from + timedelta(days=1)
        new_rec = self.copy({
            "name": "%s от %s" % (
                (self.name or "Тарифы лазерной резки").split(" от ")[0].split(" (с ")[0],
                new_from.strftime("%d.%m.%Y"),
            ),
            "date_from": new_from,
            "date_to": False,
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Тарифы лазерной резки"),
            "res_model": "pmk.laser.tariff",
            "res_id": new_rec.id,
            "view_mode": "form",
            "views": [[False, "form"]],
        }


class LaserTariffLine(models.Model):
    _name = "pmk.laser.tariff.line"
    _description = "Строка тарифа лазерной резки по толщине"
    _order = "thickness_mm asc, id asc"

    tariff_id = fields.Many2one("pmk.laser.tariff", "Тариф", required=True, ondelete="cascade")
    thickness_mm = fields.Float("Толщина, мм", digits=(6, 2), required=True)
    price_per_m = fields.Float("Рез, ₽/м", digits=(10, 2), default=0.0)
    price_per_pierce = fields.Float("Пробивка, ₽/шт", digits=(10, 2), default=0.0)
    note = fields.Char("Примечание")
