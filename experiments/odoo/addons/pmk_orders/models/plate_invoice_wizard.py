# -*- coding: utf-8 -*-
"""Быстрый подбор металлических пластин (лазерная резка листа) прямо из счёта (2026-12-11).

Два режима ввода:
  • «Партия (таблица)» — разные толщины и стали в одном заказе, чекбоксы и массовая
    корректировка выделенных позиций, быстрый ввод стрелками и вставка из Excel;
  • «Одна пластина (подробно)» — быстрый ввод («пл 300х400х10 09г2с 25шт»),
    площадь, масса из справочника листа, периметр реза, проколы, история продаж.

Два способа расчёта цены (выбирается переключателем):
  1. «По резу и проколам» — тарифы за 1 м реза и 1 пробивку подтягиваются из
     датированного справочника «Тарифы лазерной резки» (pmk.laser.tariff) по толщине
     каждой строки:
       цена = металл × коэф. на металл + длина реза (м) × цена реза + проколы × цена пробивки.
  2. «По весу (с коэф.)» — по массе/металлу с коэффициентом:
       цена = металл × коэф. по весу.
"""
import json
import math
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

STANDARD_PLATE_THICKNESS = 10.0

STEEL_CHOICES = [
    ("Ст3", "Ст3"),
    ("09Г2С", "09Г2С"),
    ("10ХСНД", "10ХСНД"),
    ("08пс", "08пс"),
]

CALC_METHOD_CHOICES = [
    ("cut", "По резу и проколам"),
    ("weight", "По весу (с коэф.)"),
]

_QTY_RE = re.compile(r"(\d+)\s*шт\b", re.I)
_SIZE3_RE = re.compile(r"(\d{2,5})\s*[хx×*]\s*(\d{2,5})\s*[хx×*]\s*(\d+(?:[.,]\d+)?)", re.I)
_SIZE2_RE = re.compile(r"(\d{2,5})\s*[хx×*]\s*(\d{2,5})", re.I)
_HOLES_EXPLICIT_RE = re.compile(r"(\d+)\s*отв\.?\s*[øØdДд]?\s*(\d+(?:[.,]\d+)?)", re.I)
_PLATE_MARKER_RE = re.compile(r"(?:^|\b)(пл|пластин\w*|косынк\w*|фасонк\w*)\b", re.I)


def _parse_holes(raw):
    """Разобрать «4х18» / «4 отв. Ø18» / «2*22» → (count, dia_mm)."""
    src = (str(raw or "")).strip()
    if not src:
        return 0, 0.0
    m = _HOLES_EXPLICIT_RE.search(src) or re.match(r"^\s*(\d+)\s*[хx×*]\s*(\d+(?:[.,]\d+)?)\s*$", src)
    if not m:
        return 0, 0.0
    cnt = int(m.group(1))
    dia = float(m.group(2).replace(",", "."))
    return (cnt, dia) if (cnt > 0 and dia > 0) else (0, 0.0)


def _find_steel(text):
    low = (text or "").lower().replace("ё", "е")
    if "09г2с" in low or "09g2s" in low:
        return "09Г2С"
    if "10хснд" in low or "15хснд" in low:
        return "10ХСНД"
    if "08пс" in low:
        return "08пс"
    return "Ст3"


def _find_plate_sheet(env, thickness=None):
    Sheet = env["pmk.metal.sheet"]
    if thickness:
        rec = Sheet.search(
            [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", float(thickness))], limit=1
        )
        if rec:
            return rec
        rec = Sheet.search([("thickness_mm", "=", float(thickness))], limit=1)
        if rec:
            return rec
    return Sheet.search(
        [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", STANDARD_PLATE_THICKNESS)], limit=1
    )


def _plate_sheet_price_sqm(env, sheet, steel, day):
    """Цена листа за 1 м² (₽) на дату day с учётом марки стали (Ст3 → None / самая дешёвая)."""
    if not sheet:
        return 0.0, 0.0
    mps = sheet.mass_per_sqm or ((sheet.thickness_mm or 0.0) * 7.85)
    tmpl = sheet.product_tmpl_id
    if not tmpl:
        return 0.0, mps
    grade = steel if steel and steel != "Ст3" else None
    seller = tmpl._pmk_find_seller(day, grade=grade)
    if not seller and grade:
        seller = tmpl._pmk_find_seller(day)
    if not seller:
        return 0.0, mps
    if tmpl._pmk_is_sqm():
        return seller.price_discounted, mps
    per_unit = sheet._pmk_mass_per_unit(tmpl)
    if per_unit:
        return mps * (seller.price_discounted / per_unit), mps
    return 0.0, mps


def _plate_calc_one(width_mm, length_mm, price_sqm, mps, holes_count=0, hole_dia_mm=0.0):
    """Расчёт 1 пластины: (area_m2, mass_kg, cut_m, pierces_auto, metal_cost)."""
    if width_mm <= 0 or length_mm <= 0:
        return 0.0, 0.0, 0.0, 0, 0.0
    area_m2 = (width_mm * length_mm) / 1_000_000.0
    mass_kg = area_m2 * (mps or 0.0)
    cut_m = 2.0 * (width_mm + length_mm) / 1000.0
    pierces = 1
    if holes_count > 0 and hole_dia_mm > 0:
        cut_m += holes_count * math.pi * hole_dia_mm / 1000.0
        pierces += holes_count
    cost = round(area_m2 * price_sqm, 2) if price_sqm > 0 else 0.0
    return round(area_m2, 4), round(mass_kg, 2), round(cut_m, 2), pierces, cost


def _plate_invoice_name(width_mm, length_mm, sheet, steel, holes_count=0, hole_dia_mm=0.0):
    """Наименование пластины в печатную форму счёта (начинается с «Пластина »,
    не совпадает с товаром «Пластина металлическая», чтобы Odoo не срезал префикс)."""
    a = int(round(width_mm))
    b = int(round(length_mm))
    thick = ("%g" % sheet.thickness_mm).replace(".", ",") if (sheet and sheet.thickness_mm) else ""
    dim = "%d×%d×%s мм" % (a, b, thick) if thick else "%d×%d мм" % (a, b)
    parts = ["Пластина %s" % dim]
    if holes_count > 0 and hole_dia_mm > 0:
        parts[0] += " (%d отв. Ø%g)" % (holes_count, hole_dia_mm)
    if sheet and sheet.sheet_type and sheet.sheet_type != "Гладкий":
        parts.append(sheet.sheet_type.lower())
    if steel:
        parts.append(steel)
    return ", ".join(parts)


def _parse_plate_text(env, text):
    """Разобрать «пл 300х400х10 09г2с 25шт» или «Пластина 300×400×10 мм (4 отв. Ø18), 09Г2С»."""
    src = (text or "").strip()
    if not src:
        return {}, _("пустая строка")
    vals = {}
    m_qty = _QTY_RE.search(src)
    if m_qty:
        vals["qty"] = int(m_qty.group(1))
    m_h = _HOLES_EXPLICIT_RE.search(src)
    if m_h:
        vals["holes_expr"] = "%sх%s" % (m_h.group(1), m_h.group(2))
    m3 = _SIZE3_RE.search(src)
    if m3:
        vals["width"] = int(m3.group(1))
        vals["length"] = int(m3.group(2))
        thick = float(m3.group(3).replace(",", "."))
        sheet = _find_plate_sheet(env, thick)
        if sheet:
            vals["sheet_id"] = sheet.id
    else:
        m2 = _SIZE2_RE.search(src)
        if not m2:
            return {}, _("не указан размер (например, 300х400х10)")
        vals["width"] = int(m2.group(1))
        vals["length"] = int(m2.group(2))
        sheet = _find_plate_sheet(env)
        if sheet:
            vals["sheet_id"] = sheet.id
    vals["steel"] = _find_steel(src)
    return vals, ""


def _ceil_rub(val):
    return float(int(val) + (1 if val > int(val) else 0)) if val > 0 else 0.0


class PlateInvoiceWizard(models.TransientModel):
    _name = "pmk.plate.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("metal_coef", "markup_coef")
    _description = "Подбор металлических пластин (лазерная резка листа) в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")

    mode = fields.Selection(
        [("batch", "Партия (таблица)"), ("single", "Одна пластина (подробно)")],
        string="Режим ввода", required=True, default="batch",
    )
    calc_method = fields.Selection(
        CALC_METHOD_CHOICES,
        string="Способ расчёта", required=True, default="cut",
    )

    # Общие параметры по умолчанию для новых строк и режима «Одна пластина»
    sheet_id = fields.Many2one(
        "pmk.metal.sheet", "Лист по умолч.",
        default=lambda self: self._default_sheet(),
    )
    steel = fields.Selection(STEEL_CHOICES, "Сталь по умолч.", required=True, default="Ст3")
    tariff_id = fields.Many2one(
        "pmk.laser.tariff", "Тариф резки",
        default=lambda self: self._default_tariff(),
        help="Справочник цен за 1 м реза и 1 пробивку по толщинам (Справочники → Тарифы лазерной резки).",
    )
    metal_coef = fields.Float(
        "Коэф. на металл", digits=(6, 2),
        default=lambda self: self._default_metal_coef(),
        help="Множитель к себестоимости листа при расчёте по резу и проколам "
             "(1,0 — металл по себестоимости + резка; 0 — давальческий лист заказчика).",
    )
    markup_coef = fields.Float(
        "Коэф. по весу", digits=(6, 2),
        default=lambda self: self._default_weight_coef(),
        help="Коэффициент к себестоимости металла при расчёте по весу изделий.",
    )

    # ── Режим «Партия (таблица)» (OWL-грид pmk_plate_batch_grid) ─────────
    batch_json = fields.Text("Партия (JSON)", default="[]")

    # ── Режим «Одна пластина (подробно)» ─────────────────────────────────
    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «пл 300х400х10 09г2с 25шт» или «пластина 1430*1100*14 2шт».",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)
    width = fields.Integer("Ширина, мм", default=300)
    length = fields.Integer("Длина, мм", default=400)
    holes_expr = fields.Char(
        "Отверстия",
        help="Необязательно: например «4х18» (4 отв. Ø18) — добавится в периметр реза, проколы и название.",
    )
    pierces = fields.Integer(
        "Проколов, шт",
        compute="_compute_single_pierces",
        help="Автоматически: 1 (контур пластины) + количество отверстий.",
    )
    cut_price = fields.Float(
        "Рез, ₽/м", digits=(10, 2),
        compute="_compute_single_rates", store=True, readonly=False,
        help="Подтягивается из тарифа лазерной резки по толщине листа; можно поправить вручную.",
    )
    pierce_price = fields.Float(
        "Пробивка, ₽/шт", digits=(10, 2),
        compute="_compute_single_rates", store=True, readonly=False,
        help="Подтягивается из тарифа лазерной резки по толщине листа; можно поправить вручную.",
    )
    qty = fields.Integer("Количество, шт", default=1)
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_single_price", store=True, readonly=False,
    )

    name = fields.Char("Наименование в счёт", compute="_compute_single_preview")
    area_one = fields.Float("Площадь 1 шт, м²", digits=(10, 4), compute="_compute_single_preview")
    mass_one = fields.Float("Масса 1 шт, кг", digits=(10, 2), compute="_compute_single_preview")
    mass_total = fields.Float("Масса всего, кг", digits=(10, 1), compute="_compute_single_total")
    cut_m = fields.Float("Периметр реза, м", digits=(10, 2), compute="_compute_single_preview")
    metal_cost = fields.Float("Металл (себест.), ₽", digits=(12, 2), compute="_compute_single_preview")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_single_total")
    warning = fields.Char("Внимание", compute="_compute_single_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_single_history")

    def _order_day(self):
        order_id = self.env.context.get("default_order_id")
        order = self.order_id or (self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"])
        return (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )

    def _default_sheet(self):
        return _find_plate_sheet(self.env).id

    def _default_tariff(self):
        return self.env["pmk.laser.tariff"]._get_current(self._order_day()).id

    def _default_metal_coef(self):
        t = self.env["pmk.laser.tariff"]._get_current(self._order_day())
        return t.default_metal_coef if t else 1.0

    def _default_weight_coef(self):
        t = self.env["pmk.laser.tariff"]._get_current(self._order_day())
        return t.default_weight_coef if t else 0.0

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        vals, err = _parse_plate_text(self.env, self.quick_text)
        if err:
            self.parse_error = err
            return
        self.parse_error = False
        for key in ("width", "length", "sheet_id", "steel", "holes_expr", "qty"):
            if vals.get(key):
                setattr(self, key, vals[key])

    @api.depends("holes_expr", "width", "length")
    def _compute_single_pierces(self):
        for w in self:
            if not (w.width and w.length):
                w.pierces = 0
                continue
            h_cnt, _ = _parse_holes(w.holes_expr)
            w.pierces = 1 + h_cnt

    @api.depends("sheet_id", "tariff_id")
    def _compute_single_rates(self):
        for w in self:
            tariff = w.tariff_id or self.env["pmk.laser.tariff"]._get_current(w._order_day())
            thick = w.sheet_id.thickness_mm if w.sheet_id else 0.0
            c_rate, p_rate = tariff._rates_for(thick) if tariff else (0.0, 0.0)
            w.cut_price = c_rate
            w.pierce_price = p_rate

    @api.depends("width", "length", "sheet_id", "steel", "holes_expr")
    def _compute_single_preview(self):
        for w in self:
            w.name = ""
            w.area_one = 0.0
            w.mass_one = 0.0
            w.cut_m = 0.0
            w.metal_cost = 0.0
            w.warning = ""
            if not (w.width and w.length):
                continue
            day = w._order_day()
            price_sqm, mps = _plate_sheet_price_sqm(self.env, w.sheet_id, w.steel, day)
            h_cnt, h_dia = _parse_holes(w.holes_expr)
            area, mass, cut, _pierces, cost = _plate_calc_one(w.width, w.length, price_sqm, mps, h_cnt, h_dia)
            w.area_one = area
            w.mass_one = mass
            w.cut_m = cut
            w.metal_cost = cost
            w.name = _plate_invoice_name(w.width, w.length, w.sheet_id, w.steel, h_cnt, h_dia)
            warns = []
            if not cost and (w.calc_method == "weight" or (w.metal_coef or 0.0) > 0):
                warns.append(_("нет цены листа в прайсах"))
            if w.calc_method == "cut" and not (w.cut_price or w.pierce_price):
                warns.append(_("для толщины %g мм не задан тариф резки") % (w.sheet_id.thickness_mm or 0.0))
            w.warning = "; ".join(warns)

    @api.depends(
        "calc_method", "metal_cost", "metal_coef", "markup_coef",
        "cut_m", "cut_price", "pierces", "pierce_price",
    )
    def _compute_single_price(self):
        for w in self:
            if w.calc_method == "weight":
                coef = w.markup_coef or 0.0
                if coef > 0 and w.metal_cost:
                    w.price_unit = _ceil_rub(w.metal_cost * coef)
            else:
                m_coef = w.metal_coef or 0.0
                c_price = w.cut_price or 0.0
                p_price = w.pierce_price or 0.0
                p_cnt = w.pierces or 0
                raw = (
                    (w.metal_cost * m_coef if (m_coef > 0 and w.metal_cost) else 0.0)
                    + (w.cut_m * c_price if (c_price > 0 and w.cut_m) else 0.0)
                    + (p_cnt * p_price if (p_price > 0 and p_cnt) else 0.0)
                )
                if raw > 0:
                    w.price_unit = _ceil_rub(raw)

    @api.depends("price_unit", "mass_one", "qty")
    def _compute_single_total(self):
        for w in self:
            q = w.qty or 0
            w.mass_total = round((w.mass_one or 0.0) * q, 1)
            w.price_total = round((w.price_unit or 0.0) * q, 2)

    @api.depends("width", "length")
    def _compute_single_history(self):
        for w in self:
            if not (w.width and w.length):
                w.history = ""
                continue
            self.env.cr.execute("""
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND l.name ~* 'пластин'
                   AND (l.name ~* %s OR l.name ~* %s)
                 ORDER BY o.date_order DESC LIMIT 3
            """, (r"%d\s*[хx×*]\s*%d" % (w.width, w.length), r"%d\s*[хx×*]\s*%d" % (w.length, w.width)))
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
    def pmk_get_plate_options(self, order_id=False, tariff_id=False):
        """Справочник листов (для выбора толщины в строках и массовых правках) и сталей."""
        Sheet = self.env["pmk.metal.sheet"]
        sheets = Sheet.search(
            [("sheet_type", "in", ["Гладкий", "Рифлёный", "Оцинкованный"])],
            order="sheet_type, thickness_mm",
        )
        # Сначала «Гладкий» (основной для пластин), затем остальные
        order_rank = {"Гладкий": 0, "Рифлёный": 1, "Оцинкованный": 2}
        sorted_sheets = sorted(
            sheets,
            key=lambda s: (order_rank.get(s.sheet_type, 9), s.thickness_mm or 0.0),
        )
        sheet_opts = []
        for s in sorted_sheets:
            thick_str = ("%g" % (s.thickness_mm or 0.0)).replace(".", ",")
            label = (
                "%s мм" % thick_str
                if s.sheet_type == "Гладкий"
                else "%s мм (%s)" % (thick_str, s.sheet_type.lower())
            )
            sheet_opts.append({
                "id": s.id,
                "label": label,
                "thickness_mm": s.thickness_mm or 0.0,
                "sheet_type": s.sheet_type or "",
            })
        return {
            "sheets": sheet_opts,
            "steels": [code for code, _ in STEEL_CHOICES],
        }

    @api.model
    def pmk_preview_batch(self, rows, default_sheet_id, default_steel, order_id=False, tariff_id=False):
        """Фоновый расчёт массы, периметра реза, проколов, себестоимости листа и тарифов резки
        для партии пластин (у каждой строки могут быть своя толщина и сталь)."""
        Sheet = self.env["pmk.metal.sheet"]
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )
        tariff = (
            self.env["pmk.laser.tariff"].browse(tariff_id)
            if tariff_id
            else self.env["pmk.laser.tariff"]._get_current(day)
        )
        price_cache = {}
        sheet_cache = {}

        def _get_sheet(sid):
            sid = int(sid or 0) or int(default_sheet_id or 0)
            if sid not in sheet_cache:
                sheet_cache[sid] = Sheet.browse(sid) if sid else Sheet
            return sheet_cache[sid]

        def _get_price(sheet, steel_val):
            key = (sheet.id if sheet else 0, steel_val or "Ст3")
            if key not in price_cache:
                price_cache[key] = _plate_sheet_price_sqm(self.env, sheet, key[1], day)
            return price_cache[key]

        out = []
        for r in rows or []:
            uid = r.get("uid")
            w = int(r.get("width") or 0)
            l = int(r.get("length") or 0)
            row_sheet = _get_sheet(r.get("sheet_id"))
            row_steel = r.get("steel") or default_steel or "Ст3"
            thick = row_sheet.thickness_mm if row_sheet else 0.0
            c_rate, p_rate = tariff._rates_for(thick) if tariff else (0.0, 0.0)

            if not (w > 0 and l > 0):
                out.append({
                    "uid": uid,
                    "area_one": 0.0,
                    "mass_one": 0.0,
                    "cut_m": 0.0,
                    "pierces_auto": 0,
                    "metal_cost": 0.0,
                    "cut_rate": c_rate,
                    "pierce_rate": p_rate,
                    "thickness_mm": thick,
                    "error": "",
                })
                continue

            price_sqm, mps = _get_price(row_sheet, row_steel)
            h_cnt, h_dia = _parse_holes(r.get("holes_expr"))
            area, mass, cut, pierces_auto, cost = _plate_calc_one(w, l, price_sqm, mps, h_cnt, h_dia)
            out.append({
                "uid": uid,
                "area_one": area,
                "mass_one": mass,
                "cut_m": cut,
                "pierces_auto": pierces_auto,
                "metal_cost": cost,
                "cut_rate": c_rate,
                "pierce_rate": p_rate,
                "thickness_mm": thick,
                "error": "",
            })
        return out

    def action_open_tariff(self):
        """Открыть справочник тарифов лазерной резки."""
        self.ensure_one()
        tariff = self.tariff_id or self.env["pmk.laser.tariff"]._get_current(self._order_day())
        return {
            "type": "ir.actions.act_window",
            "name": _("Тарифы лазерной резки"),
            "res_model": "pmk.laser.tariff",
            "res_id": tariff.id,
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "current",
        }

    def _save_lines(self):
        self.ensure_one()
        tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите ширину и длину пластины."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
            }
            if self.line_id:
                self.line_id._pmk_update_from_picker(vals)
                if self.line_id.pmk_spec_product_id and self.order_id.pmk_spec_id:
                    self.order_id._pmk_fill_spec_product_details(
                        self.order_id.pmk_spec_id, self.line_id, self.line_id.pmk_spec_product_id
                    )
            else:
                self.order_id.write({"order_line": [Command.create(vals)]})
                self._sync_order_spec()
            return

        # Режим «Партия (таблица)»
        try:
            raw_rows = json.loads(self.batch_json or "[]")
        except Exception:
            raw_rows = []
        Sheet = self.env["pmk.metal.sheet"]
        valid = []
        for r in raw_rows or []:
            w = int(r.get("width") or 0)
            l = int(r.get("length") or 0)
            if not (w > 0 and l > 0):
                continue
            sid = int(r.get("sheet_id") or 0)
            row_sheet = Sheet.browse(sid) if sid else self.sheet_id
            row_steel = r.get("steel") or self.steel
            h_cnt, h_dia = _parse_holes(r.get("holes_expr"))
            valid.append({
                "name": _plate_invoice_name(w, l, row_sheet, row_steel, h_cnt, h_dia),
                "qty": max(1, int(r.get("qty") or 1)),
                "price_unit": float(r.get("price_unit") or 0.0),
            })
        if not valid:
            raise UserError(_("Введите хотя бы одну пластину (ширину и длину)."))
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
            self._sync_order_spec()

    def _sync_order_spec(self):
        """Сразу перенести добавленные пластины в расчёт счёта (или создать
        расчёт), чтобы спецификация, раскрой и вес были готовы автоматически."""
        order = self.order_id
        if not order or order.pmk_is_revision or order.state == "cancel":
            return
        if order.pmk_spec_id:
            order._pmk_push_unlinked_lines_to_spec(order.pmk_spec_id)
        else:
            order._pmk_ensure_spec_record()

    def action_add_to_invoice(self):
        self._save_lines()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._save_lines()
        return {
            "type": "ir.actions.act_window",
            "name": _("Пластины (лазерная резка)"),
            "res_model": "pmk.plate.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "single",
                "default_calc_method": self.calc_method,
                "default_sheet_id": self.sheet_id.id,
                "default_steel": self.steel,
                "default_tariff_id": self.tariff_id.id,
                "default_metal_coef": self.metal_coef,
                "default_markup_coef": self.markup_coef,
            },
        }


class SaleOrderPlatePicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "plate",
            "label": _("Пластина (лазерная резка)"),
            "icon": "fa-square-o",
            "method": "action_pmk_add_plate_wizard",
        })
        return items

    def action_pmk_add_plate_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Пластины (лазерная резка)"),
            "res_model": "pmk.plate.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def _pmk_fill_spec_product_details(self, spec, line, product):
        """Автозаполнение спецификации металла в расчёте при «Создать → Расчёт»
        для строк с пластинами (лазерная резка листа)."""
        if super()._pmk_fill_spec_product_details(spec, line, product):
            return True
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        tmpl = line.product_template_id or line.product_id.product_tmpl_id
        low = (line.name or "").strip().lower()
        if not ((plate_tmpl and tmpl == plate_tmpl) or low.startswith("пластина ")):
            return False
        vals, err = _parse_plate_text(self.env, line.name or "")
        if err or not (vals.get("width") and vals.get("length") and vals.get("sheet_id")):
            return False
        sheet = self.env["pmk.metal.sheet"].browse(vals["sheet_id"])
        if not sheet.exists() or not sheet.thickness_mm:
            return False
        details = [{
            "name": _("Пластина %(w)d×%(l)d", w=vals["width"], l=vals["length"]),
            "kind": "sheet",
            "thickness": sheet.thickness_mm,
            "sheet_type": sheet.sheet_type or "Гладкий",
            "a": float(vals["width"]),
            "b": float(vals["length"]),
            "qty": 1,
            "grade": vals.get("steel") or False,
        }]
        qty = max(1, int(round(line.product_uom_qty or 1)))
        spec._pmk_konstr_put(line.name or product.name, qty, line.price_unit, details, product=product)
        return True


class SaleOrderLinePlatePicker(models.Model):
    _inherit = "sale.order.line"

    def _pmk_try_expand_plate_text(self, text):
        src = (text or "").strip()
        if not src or src.startswith("Пластина "):
            return None
        if not _PLATE_MARKER_RE.search(src):
            return None
        vals, err = _parse_plate_text(self.env, src)
        if err or not (vals.get("width") and vals.get("length")):
            return None
        sheet = self.env["pmk.metal.sheet"].browse(vals["sheet_id"]) if vals.get("sheet_id") else False
        h_cnt, h_dia = _parse_holes(vals.get("holes_expr"))
        return {
            "name": _plate_invoice_name(vals["width"], vals["length"], sheet, vals.get("steel"), h_cnt, h_dia),
            "qty": vals.get("qty"),
        }

    def _pmk_apply_plate_expansion(self, info, drop_temp_tmpl=None):
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        self.name = info["name"]
        if plate_tmpl:
            self.product_template_id = plate_tmpl
            self.product_id = plate_tmpl.product_variant_id
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if drop_temp_tmpl and drop_temp_tmpl.id and (not plate_tmpl or drop_temp_tmpl.id != plate_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            if custom_cat and drop_temp_tmpl.categ_id == custom_cat and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_plate_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        if plate_tmpl and tmpl.id == plate_tmpl.id:
            return
        info = self._pmk_try_expand_plate_text(tmpl.name)
        if info:
            self._pmk_apply_plate_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_plate_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        info = self._pmk_try_expand_plate_text(self.name)
        if info:
            self._pmk_apply_plate_expansion(info)

    @api.depends("product_id")
    def _compute_name(self):
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: plate_tmpl
            and (l.product_id.product_tmpl_id == plate_tmpl or l.product_template_id == plate_tmpl)
            and l.name and l.name.startswith("Пластина ")
        )
        super(SaleOrderLinePlatePicker, self - keep)._compute_name()

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        if not plate_tmpl:
            return
        for line in self:
            if (line.product_template_id == plate_tmpl
                    or line.product_id.product_tmpl_id == plate_tmpl):
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        plate_tmpl = self.env.ref("pmk_orders.product_plate_typical", raise_if_not_found=False)
        if plate_tmpl and (self.product_template_id == plate_tmpl
                           or self.product_id.product_tmpl_id == plate_tmpl):
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_mode": "single",
                "default_qty": max(1, int(round(self.product_uom_qty or 1))),
                "default_price_unit": self.price_unit or 0.0,
            }
            if self.name:
                vals, err = _parse_plate_text(self.env, self.name)
                if not err and vals:
                    for key in ("width", "length", "sheet_id", "steel", "holes_expr"):
                        if vals.get(key):
                            ctx["default_" + key] = vals[key]
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры пластины"),
                "res_model": "pmk.plate.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()
