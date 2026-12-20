# -*- coding: utf-8 -*-
"""Быстрый подбор фундаментного болта прямо в счёте покупателю (2026-12-11).

Менеджер нажимает «+ Фундаментный болт» в счёте покупателю, вводит либо
короткую строку («бф 2.1 м30 600 09г2с 16шт»), либо выбирает параметры
(тип, диаметр, длину, сталь, кол-во). Окно мгновенно считает массу по ГОСТ,
себестоимость по актуальным прайсам круга и листа + последнюю цену гайки/шайбы
и итоговую цену по Ценовой политике, показывает прошлые продажи и добавляет
готовую строку в счёт.
"""
import json
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_bridge.tools import spec_text

from ..tools import gost, parse as bolt_parse
from .bolt import DIAMETERS, NUT_KINDS, STEELS


class BoltInvoiceWizard(models.TransientModel):
    _name = "pmk.bolt.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("markup_pct",)
    _description = "Подбор фундаментного болта в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")
    mode = fields.Selection(
        [("batch", "Партия (таблица)"), ("single", "Один болт (подробно)")],
        string="Режим", default="batch", required=True,
    )
    batch_json = fields.Text("Строки партии (JSON)", default="[]")

    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «бф 2.1 м30 600 09г2с 16шт» или «1.1 м24х800 ст3 40шт» — "
             "поля ниже заполнятся сами.",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)

    bolt_type = fields.Selection(
        [(k, v["label"]) for k, v in gost.TYPES.items()],
        "Тип", required=True, default="1.1",
    )
    diameter = fields.Selection(DIAMETERS, "Диаметр", required=True, default="24")
    length = fields.Integer("Длина L, мм", required=True, default=800)
    thread_len = fields.Integer(
        "Резьба, мм", compute="_compute_thread_len", store=True, readonly=False,
        help="По ГОСТ — по диаметру; можно увеличить для удлинённой резьбы.",
    )
    steel = fields.Selection(STEELS, "Сталь", required=True, default="09Г2С")
    nut_kind = fields.Selection(NUT_KINDS, "Гайки", required=True, default="plain")
    qty = fields.Integer("Количество, шт", required=True, default=1)

    # Покупные комплектующие: подставляем последнюю известную цену, можно поправить.
    nut_price = fields.Float(
        "Цена 1 гайки, ₽", digits=(10, 2),
        compute="_compute_buy_defaults", store=True, readonly=False,
    )
    washer_price = fields.Float(
        "Цена 1 шайбы, ₽", digits=(10, 2),
        compute="_compute_buy_defaults", store=True, readonly=False,
    )
    markup_pct = fields.Float(
        "Наценка, %", digits=(6, 1),
        compute="_compute_markup_default", store=True, readonly=False,
    )

    # Расчётные поля (живой предпросмотр прямо в окне)
    name = fields.Char("Наименование в счёт", compute="_compute_preview")
    mass_one = fields.Float("Масса 1 шт, кг", digits=(10, 2), compute="_compute_preview")
    mass_total = fields.Float("Общий вес, кг", digits=(10, 1), compute="_compute_preview")
    stud_cost = fields.Float("Шпилька (круг), ₽", digits=(10, 2), compute="_compute_preview")
    plate_cost = fields.Float("Плита (лист), ₽", digits=(10, 2), compute="_compute_preview")
    cost_one = fields.Float("Себестоимость 1 шт, ₽", digits=(12, 2), compute="_compute_preview")
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_price_unit", store=True, readonly=False,
    )
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_price_total")
    warning = fields.Char("Внимание", compute="_compute_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_history")

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        vals, _notes, err = bolt_parse.parse(self.quick_text)
        if err:
            self.parse_error = err
            return
        self.parse_error = False
        if vals.get("bolt_type"):
            self.bolt_type = vals["bolt_type"]
        if vals.get("diameter"):
            self.diameter = str(vals["diameter"])
        if vals.get("length"):
            self.length = vals["length"]
        if vals.get("thread_len"):
            self.thread_len = vals["thread_len"]
        if vals.get("steel"):
            self.steel = vals["steel"]
        if vals.get("nut_kind"):
            self.nut_kind = vals["nut_kind"]
        if vals.get("qty"):
            self.qty = vals["qty"]
        if vals.get("nut_price"):
            self.nut_price = vals["nut_price"]

    @api.depends("diameter")
    def _compute_thread_len(self):
        for w in self:
            w.thread_len = gost.SIZES[int(w.diameter)]["l0"] if w.diameter else 0

    @api.depends("order_id")
    def _compute_markup_default(self):
        Policy = self.env["pmk.price.policy"]
        for w in self:
            day = (fields.Date.to_date(w.order_id.date_order)
                   if w.order_id and w.order_id.date_order
                   else fields.Date.context_today(self))
            w.markup_pct = Policy._pmk_markup("bolt", day) or 0.0

    def _last_part_price(self, key):
        self.ensure_one()
        if not self.diameter:
            return 0.0
        domain = [("auto_key", "=", key), ("price_unit", ">", 0), ("line_id.diameter", "=", self.diameter)]
        if key == "nut":
            domain.append(("line_id.nut_kind", "=", self.nut_kind or "plain"))
        prev = self.env["pmk.bolt.part"].search(domain, order="write_date desc, id desc", limit=1)
        return prev.price_unit if prev else 0.0

    @api.depends("diameter", "nut_kind")
    def _compute_buy_defaults(self):
        for w in self:
            w.nut_price = w._last_part_price("nut")
            w.washer_price = w._last_part_price("washer")

    def _ref_price_ton(self, record, grade=None):
        tmpl = record.product_tmpl_id if record else False
        if not tmpl:
            return 0.0
        day = (fields.Date.to_date(self.order_id.date_order)
               if self.order_id and self.order_id.date_order
               else fields.Date.context_today(self))
        avg_p = tmpl._pmk_avg_price(day, grade=grade) if hasattr(tmpl, "_pmk_avg_price") else 0.0
        if not avg_p:
            seller = tmpl._pmk_find_seller(day, grade=grade)
            avg_p = seller.price_discounted if seller else 0.0
        if not avg_p:
            return 0.0
        return spec_text.per_ton(avg_p, record._pmk_mass_per_unit(tmpl))

    @api.depends("bolt_type", "diameter", "length", "thread_len", "steel", "nut_kind",
                 "qty", "nut_price", "washer_price")
    def _compute_preview(self):
        Profile = self.env["pmk.metal.profile"]
        Sheet = self.env["pmk.metal.sheet"]
        for w in self:
            d = int(w.diameter or 0)
            if not (w.bolt_type and d and w.length):
                w.name = ""
                w.mass_one = w.mass_total = w.stud_cost = w.plate_cost = w.cost_one = 0.0
                w.warning = ""
                continue
            problem = gost.check(w.bolt_type, d)
            if problem:
                w.name = ""
                w.mass_one = w.mass_total = w.stud_cost = w.plate_cost = w.cost_one = 0.0
                w.warning = problem
                continue
            spec, s = gost.TYPES[w.bolt_type], gost.SIZES[d]
            thread = w.thread_len or s["l0"]
            grade = "09Г2С" if w.steel == "09Г2С" else None

            round_rec = Profile.search(
                [("profile_type", "=", "Круг"), ("size_label", "=", "d%s" % s["d1"])], limit=1)
            stud_ton = w._ref_price_ton(round_rec, grade)
            stud_kg = round(gost.stud_kg(w.bolt_type, d, w.length), 3)
            stud_cost = round(stud_kg * stud_ton / 1000.0, 2)

            plate_cost = 0.0
            notes = []
            if gost.table_mass(w.bolt_type, d, w.length) is None:
                notes.append(_("длина не из ряда ГОСТ — масса по соседним длинам"))
            if thread > s["l0"]:
                notes.append(_("удлинённая резьба (+%s мм)") % (thread - s["l0"]))
            if not stud_ton:
                notes.append(_("нет цены круга %s в прайсах") % s["d1"])

            if spec["plate"]:
                _b, t, kg = s["plate"]
                sheet_rec = Sheet.search(
                    [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", t)], limit=1)
                sheet_ton = w._ref_price_ton(sheet_rec, grade)
                plate_cost = round(kg * sheet_ton / 1000.0, 2)
                if not sheet_ton:
                    notes.append(_("нет цены листа %s мм в прайсах") % t)

            nuts_cost = (w.nut_price or 0.0) * spec["nuts"]
            washer_cost = w.washer_price or 0.0
            if not w.nut_price:
                notes.append(_("цена гайки не указана"))
            if not w.washer_price:
                notes.append(_("цена шайбы не указана"))

            mass_one = gost.mass(w.bolt_type, d, w.length)
            w.name = gost.name(w.bolt_type, d, w.length, thread, w.steel)
            w.mass_one = mass_one
            w.mass_total = round(mass_one * (w.qty or 0), 1)
            w.stud_cost = stud_cost
            w.plate_cost = plate_cost
            w.cost_one = round(stud_cost + plate_cost + nuts_cost + washer_cost, 2)
            w.warning = "; ".join(notes)

    @api.depends("cost_one", "markup_pct")
    def _compute_price_unit(self):
        for w in self:
            raw = (w.cost_one or 0.0) * (1.0 + (w.markup_pct or 0.0) / 100.0)
            w.price_unit = float(int(raw) + (1 if raw > int(raw) else 0)) if raw else 0.0

    @api.depends("price_unit", "qty")
    def _compute_price_total(self):
        for w in self:
            w.price_total = round((w.price_unit or 0.0) * (w.qty or 0), 2)

    @api.depends("bolt_type", "diameter", "length", "steel")
    def _compute_history(self):
        for w in self:
            if not (w.bolt_type and w.diameter and w.length):
                w.history = ""
                continue
            size = r"М-?\s*%s\s*[хx×*]\s*%s(\D|$)" % (int(w.diameter), int(w.length))
            steel = "09Г2С" if w.steel == "09Г2С" else r"(ВСт3|Ст3)"
            self.env.cr.execute("""
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND l.name ~* '(болт|анкер).{0,30}фундамент|фундамент.{0,20}(болт|анкер)'
                   AND l.name ~* %s AND l.name ~* %s AND l.name ~* %s
                 ORDER BY o.date_order DESC LIMIT 3
            """, (size, r"(тип\s*)?" + re.escape(w.bolt_type) + r"\.?\s*М", steel))
            rows = self.env.cr.fetchall()
            if not rows:
                w.history = _("Этот размер раньше не продавали")
            else:
                w.history = "; ".join(
                    "%s ₽ — %s, %s" % (
                        "{:,.0f}".format(price).replace(",", " "),
                        (partner or "")[:28],
                        date.strftime("%m.%Y"),
                    ) for price, date, partner in rows
                )

    @api.model
    def pmk_bolt_options(self):
        """Списки типов и диаметров ГОСТ для пакетного грида."""
        return {
            "types": [{"code": k, "label": k} for k in gost.TYPES.keys()],
            "diameters": [int(d) for d in sorted(gost.SIZES)],
        }

    @api.model
    def pmk_preview_batch(self, rows, steel, nut_kind, markup_pct, order_id=False):
        """Фоновый расчёт массы, себестоимости и цены для пакетной таблицы болтов."""
        Profile = self.env["pmk.metal.profile"]
        Sheet = self.env["pmk.metal.sheet"]
        Part = self.env["pmk.bolt.part"]
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        steel_val = steel or "09Г2С"
        grade = "09Г2С" if steel_val == "09Г2С" else None
        nk = nut_kind or "plain"
        mpct = float(markup_pct or 0.0)

        def _ref_ton(rec):
            tmpl = rec.product_tmpl_id if rec else False
            if not tmpl:
                return 0.0
            seller = tmpl._pmk_find_seller(day, grade=grade)
            if not seller:
                return 0.0
            return spec_text.per_ton(seller.price_discounted, rec._pmk_mass_per_unit(tmpl))

        out = []
        for r in (rows or []):
            bt = str(r.get("bolt_type") or "1.1").strip()
            try:
                d = int(r.get("diameter") or 0)
            except (TypeError, ValueError):
                d = 0
            try:
                length = int(r.get("length") or 0)
            except (TypeError, ValueError):
                length = 0
            qty = max(1, int(r.get("qty") or 1))
            if not (bt and d and length):
                out.append({"name": "", "mass_one": 0.0, "mass_total": 0.0, "cost_one": 0.0, "price_auto": 0.0, "error": ""})
                continue
            problem = gost.check(bt, d)
            if problem:
                out.append({"name": "", "mass_one": 0.0, "mass_total": 0.0, "cost_one": 0.0, "price_auto": 0.0, "error": problem})
                continue
            spec, s = gost.TYPES[bt], gost.SIZES[d]
            thread = s["l0"]
            round_rec = Profile.search([("profile_type", "=", "Круг"), ("size_label", "=", "d%s" % s["d1"])], limit=1)
            stud_cost = round(round(gost.stud_kg(bt, d, length), 3) * _ref_ton(round_rec) / 1000.0, 2)
            plate_cost = 0.0
            if spec["plate"]:
                _b, t, kg = s["plate"]
                sheet_rec = Sheet.search([("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", t)], limit=1)
                plate_cost = round(kg * _ref_ton(sheet_rec) / 1000.0, 2)
            nut_prev = Part.search([("auto_key", "=", "nut"), ("price_unit", ">", 0), ("line_id.diameter", "=", str(d)), ("line_id.nut_kind", "=", nk)], order="write_date desc, id desc", limit=1)
            wash_prev = Part.search([("auto_key", "=", "washer"), ("price_unit", ">", 0), ("line_id.diameter", "=", str(d))], order="write_date desc, id desc", limit=1)
            nuts_cost = (nut_prev.price_unit if nut_prev else 0.0) * spec["nuts"]
            wash_cost = wash_prev.price_unit if wash_prev else 0.0
            cost_one = round(stud_cost + plate_cost + nuts_cost + wash_cost, 2)
            raw = cost_one * (1.0 + mpct / 100.0)
            price_auto = float(round(raw)) if raw > 0 else 0.0
            mass_one = gost.mass(bt, d, length)
            out.append({
                "name": gost.name(bt, d, length, thread, steel_val),
                "mass_one": round(mass_one, 2),
                "mass_total": round(mass_one * qty, 1),
                "cost_one": cost_one,
                "price_auto": price_auto,
                "error": "",
            })
        return out

    def _add_line(self):
        self.ensure_one()
        tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        if self.mode == "single" or self.line_id:
            if not self.name:
                raise UserError(self.warning or _("Укажите корректные параметры фундаментного болта."))
            if self.qty <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": round(self.price_unit or 0.0),
            }
            if self.line_id:
                self.line_id._pmk_update_from_picker(vals)
            else:
                self.order_id.write({"order_line": [Command.create(vals)]})
            return

        # Режим «Партия (таблица)»
        try:
            raw_rows = json.loads(self.batch_json or "[]")
        except Exception:
            raw_rows = []
        valid = []
        errors = []
        steel_val = self.steel or "09Г2С"
        for idx, r in enumerate(raw_rows or [], start=1):
            bt = str(r.get("bolt_type") or "1.1").strip()
            try:
                d = int(r.get("diameter") or 0)
            except (TypeError, ValueError):
                d = 0
            try:
                length = int(r.get("length") or 0)
            except (TypeError, ValueError):
                length = 0
            if not (d > 0 and length > 0):
                continue
            problem = gost.check(bt, d)
            if problem:
                errors.append(_("Строка %d (тип %s М%d×%d): %s") % (idx, bt, d, length, problem))
                continue
            thread = gost.SIZES[d]["l0"]
            qty = max(1, int(r.get("qty") or 1))
            price_u = round(float(r.get("price_unit") or 0.0))
            valid.append({
                "name": gost.name(bt, d, length, thread, steel_val),
                "qty": qty,
                "price_unit": price_u,
            })
        if errors:
            raise UserError("\n".join(errors))
        if not valid:
            raise UserError(_("Введите хотя бы один болт (диаметр и длину)."))
        cmds = [
            Command.create({
                "product_id": product.id,
                "name": row["name"],
                "product_uom_qty": row["qty"],
                "price_unit": row["price_unit"],
            })
            for row in valid
        ]
        if cmds:
            self.order_id.write({"order_line": cmds})

    def action_add_to_invoice(self):
        self._add_line()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._add_line()
        return {
            "type": "ir.actions.act_window",
            "name": _("Подобрать фундаментный болт"),
            "res_model": "pmk.bolt.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_bolt_type": self.bolt_type,
                "default_steel": self.steel,
                "default_nut_kind": self.nut_kind,
            },
        }


class SaleOrderBoltPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "bolt",
            "label": _("Фундаментный болт (ГОСТ)"),
            "icon": "fa-wrench",
            "method": "action_pmk_add_bolt_wizard",
        })
        return items

    def action_pmk_add_bolt_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Подобрать фундаментный болт"),
            "res_model": "pmk.bolt.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def _pmk_fill_spec_product_details(self, spec, line, product):
        """Автозаполнение спецификации металла в расчёте при «Создать → Расчёт»
        для строк с фундаментными болтами ГОСТ 24379.1-2012."""
        if super()._pmk_fill_spec_product_details(spec, line, product):
            return True
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        tmpl = line.product_template_id or line.product_id.product_tmpl_id
        low = (line.name or "").strip().lower()
        if not ((bolt_tmpl and tmpl == bolt_tmpl) or low.startswith(("болт фундаментный", "фундаментный болт"))):
            return False
        vals, _notes, err = bolt_parse.parse(line.name or "")
        if err or not (vals.get("bolt_type") and vals.get("diameter") and vals.get("length")):
            return False
        btype = vals["bolt_type"]
        d = int(vals["diameter"])
        length = int(vals["length"])
        if btype not in gost.TYPES or d not in gost.SIZES:
            return False
        g_spec, s = gost.TYPES[btype], gost.SIZES[d]
        grade = vals.get("steel") or "Ст3"
        if not self.env["pmk.metal.profile"].search(
            [("profile_type", "=", "Круг"), ("size_label", "=", "d%s" % s["d1"])], limit=1
        ):
            return False

        def _last_price(key):
            prev = self.env["pmk.bolt.part"].search(
                [("auto_key", "=", key), ("price_unit", ">", 0), ("line_id.diameter", "=", str(d))],
                order="write_date desc, id desc", limit=1,
            )
            return prev.price_unit if prev else 0.0

        details = [{
            "name": _("Шпилька поз. %s") % g_spec["pos"],
            "kind": "linear",
            "profile_type": "Круг",
            "size": "d%s" % s["d1"],
            "length": round(gost.blank_mm(btype, d, length)),
            "qty": 1,
            "grade": grade,
        }]
        if g_spec["plate"]:
            b, t, _kg = s["plate"]
            if self.env["pmk.metal.sheet"].search(
                [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", float(t))], limit=1
            ):
                details.append({
                    "name": _("Плита %(b)s×%(b)s×%(t)s", b=b, t=t),
                    "kind": "sheet",
                    "thickness": t,
                    "a": b,
                    "b": b,
                    "qty": 1,
                    "grade": grade,
                })
        if g_spec.get("nuts"):
            details.append({
                "name": _("Гайка"),
                "kind": "fastener",
                "type": "nut",
                "size": "М%s" % d,
                "gost": gost.NUT_GOST[d],
                "label": _("Гайка М%(d)s %(g)s", d=d, g=gost.NUT_GOST[d]),
                "weight": gost.NUT_KG[d],
                "qty": g_spec["nuts"],
                "price_unit": _last_price("nut"),
            })
        if s.get("w"):
            details.append({
                "name": _("Шайба"),
                "kind": "fastener",
                "type": "washer",
                "size": "М%s" % d,
                "gost": "ГОСТ 24379.1-2012",
                "label": _("Шайба М%s ГОСТ 24379.1-2012") % d,
                "weight": s["w"],
                "qty": 1,
                "price_unit": _last_price("washer"),
            })
        qty = max(1, int(round(line.product_uom_qty or 1)))
        spec._pmk_konstr_put(line.name or product.name, qty, line.price_unit, details, product=product)
        return True


class SaleOrderLineBoltWizard(models.Model):
    _inherit = "sale.order.line"

    def _pmk_try_expand_bolt_text(self, text, allow_gost=False):
        """Распознать краткое наименование вроде «БФ 2.1 М30 600» или «бф м24х820 09г2с»
        и рассчитать полное ГОСТ-наименование, количество и цену.
        Возвращает dict(name, qty, price_unit) или None."""
        src = (text or "").strip()
        if not src or (not allow_gost and "ГОСТ 24379.1" in src):
            return None
        # Не срабатывать на обычных словах — требуем явный маркер болта (бф/болт/анкер) или тип X.Y + М
        low = src.lower()
        has_marker = bool(re.search(r"\b(бф|болт|анкер)", low))
        if not (has_marker or re.search(r"[12][.,][12]\s+м\s*-?\s*\d", low)):
            return None
        vals, _notes, err = bolt_parse.parse(src)
        # Если явно написано «бф ...» / «болт ...», но тип не указан (напр. «бф м24х820 09г2с»),
        # берём самый ходовой тип 1.1 по умолчанию.
        if err and has_marker and "не указан тип" in err:
            vals, _notes, err = bolt_parse.parse("1.1 " + src)
        if err or not (vals.get("bolt_type") and vals.get("diameter") and vals.get("length")):
            return None

        bolt_type = vals["bolt_type"]
        d = int(vals["diameter"])
        length = int(vals["length"])
        spec, s = gost.TYPES[bolt_type], gost.SIZES[d]
        thread = int(vals.get("thread_len") or s["l0"])
        steel = vals.get("steel") or "09Г2С"
        nut_kind = vals.get("nut_kind") or "plain"
        grade = "09Г2С" if steel == "09Г2С" else None

        order = self.order_id
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))

        def _ref_ton(rec):
            tmpl = rec.product_tmpl_id if rec else False
            if not tmpl:
                return 0.0
            seller = tmpl._pmk_find_seller(day, grade=grade)
            if not seller:
                return 0.0
            return spec_text.per_ton(seller.price_discounted, rec._pmk_mass_per_unit(tmpl))

        round_rec = self.env["pmk.metal.profile"].search(
            [("profile_type", "=", "Круг"), ("size_label", "=", "d%s" % s["d1"])], limit=1)
        stud_cost = round(round(gost.stud_kg(bolt_type, d, length), 3) * _ref_ton(round_rec) / 1000.0, 2)

        plate_cost = 0.0
        if spec["plate"]:
            _b, t, kg = s["plate"]
            sheet_rec = self.env["pmk.metal.sheet"].search(
                [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", t)], limit=1)
            plate_cost = round(kg * _ref_ton(sheet_rec) / 1000.0, 2)

        def _last_price(key):
            dom = [("auto_key", "=", key), ("price_unit", ">", 0), ("line_id.diameter", "=", str(d))]
            if key == "nut":
                dom.append(("line_id.nut_kind", "=", nut_kind))
            prev = self.env["pmk.bolt.part"].search(dom, order="write_date desc, id desc", limit=1)
            return prev.price_unit if prev else 0.0

        nut_price = float(vals.get("nut_price") or _last_price("nut"))
        washer_price = float(_last_price("washer"))
        cost_one = stud_cost + plate_cost + nut_price * spec["nuts"] + washer_price
        markup = self.env["pmk.price.policy"]._pmk_markup("bolt", day) or 0.0
        raw = cost_one * (1.0 + markup / 100.0)
        price_unit = float(int(raw) + (1 if raw > int(raw) else 0)) if raw else 0.0

        return {
            "name": gost.name(bolt_type, d, length, thread, steel),
            "qty": vals.get("qty"),
            "price_unit": price_unit,
        }

    def _pmk_apply_bolt_expansion(self, info, drop_temp_tmpl=None):
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        # Сначала записываем ГОСТ-наименование: _compute_name его не затрёт,
        # а _compute_price_unit при смене product_id сразу возьмёт расчётную цену.
        self.name = info["name"]
        if bolt_tmpl:
            self.product_template_id = bolt_tmpl
            self.product_id = bolt_tmpl.product_variant_id
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if info.get("price_unit"):
            self.price_unit = info["price_unit"]
        # Если менеджер ввёл «БФ 2.1 М30 600» через быстрое создание в поле Номенклатура —
        # не оставляем пустую карточку-дубль в Индивидуальных изделиях.
        if drop_temp_tmpl and drop_temp_tmpl.id and (not bolt_tmpl or drop_temp_tmpl.id != bolt_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            if custom_cat and drop_temp_tmpl.categ_id == custom_cat and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_bolt_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        if bolt_tmpl and tmpl.id == bolt_tmpl.id:
            return
        info = self._pmk_try_expand_bolt_text(tmpl.name)
        if info:
            self._pmk_apply_bolt_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_bolt_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        is_bolt_line = bool(
            bolt_tmpl and (self.product_template_id == bolt_tmpl or self.product_id.product_tmpl_id == bolt_tmpl)
        )
        # Если это уже строка фундаментного болта и менеджер руками поправил длину/диаметр/сталь
        # в ГОСТ-наименовании — пересчитываем цену автоматически.
        if is_bolt_line and "ГОСТ 24379.1" in self.name:
            info = self._pmk_try_expand_bolt_text(self.name, allow_gost=True)
            if info and info.get("price_unit"):
                self.price_unit = info["price_unit"]
            return
        info = self._pmk_try_expand_bolt_text(self.name)
        if info:
            self._pmk_apply_bolt_expansion(info)

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        if not bolt_tmpl:
            return
        for line in self:
            if (line.product_template_id == bolt_tmpl
                    or line.product_id.product_tmpl_id == bolt_tmpl):
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        if bolt_tmpl and (self.product_template_id == bolt_tmpl
                          or self.product_id.product_tmpl_id == bolt_tmpl):
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_qty": max(1, int(round(self.product_uom_qty or 1))),
            }
            if self.name:
                vals, _notes, err = bolt_parse.parse(self.name)
                if not err and vals:
                    if vals.get("bolt_type"):
                        ctx["default_bolt_type"] = vals["bolt_type"]
                    if vals.get("diameter"):
                        ctx["default_diameter"] = str(vals["diameter"])
                    if vals.get("length"):
                        ctx["default_length"] = vals["length"]
                    if vals.get("thread_len"):
                        ctx["default_thread_len"] = vals["thread_len"]
                    if vals.get("steel"):
                        ctx["default_steel"] = vals["steel"]
                    if vals.get("nut_kind"):
                        ctx["default_nut_kind"] = vals["nut_kind"]
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры фундаментного болта"),
                "res_model": "pmk.bolt.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()

    @api.depends("product_id")
    def _compute_name(self):
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: bolt_tmpl
            and (l.product_id.product_tmpl_id == bolt_tmpl or l.product_template_id == bolt_tmpl)
            and l.name and "ГОСТ 24379.1" in l.name
        )
        super(SaleOrderLineBoltWizard, self - keep)._compute_name()

    def _get_display_price(self):
        bolt_tmpl = self.env.ref("pmk_bolt.product_bolt_typical", raise_if_not_found=False)
        if (bolt_tmpl
                and (self.product_id.product_tmpl_id == bolt_tmpl or self.product_template_id == bolt_tmpl)
                and self.name and "ГОСТ 24379.1" in self.name):
            info = self._pmk_try_expand_bolt_text(self.name, allow_gost=True)
            if info and info.get("price_unit"):
                return info["price_unit"]
        return super()._get_display_price()

    def action_pmk_add_bolt_wizard(self):
        order_id = self.env.context.get("order_id") or (self[:1].order_id.id if self else False)
        if not order_id:
            raise UserError(_("Сначала сохраните счёт, чтобы добавить фундаментный болт."))
        return self.env["sale.order"].browse(order_id).action_pmk_add_bolt_wizard()
