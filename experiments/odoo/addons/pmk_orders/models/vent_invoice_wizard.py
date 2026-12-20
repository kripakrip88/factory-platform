# -*- coding: utf-8 -*-
"""Быстрый подбор зонтов вентиляционных прямо из счёта покупателю (2026-12-11).

Два режима в одном окне (переключатель сверху):
  • «Партия (таблица)» — общие Металл (толщина), Цвет/покрытие и Свес в шапке
    + таблица размеров шахт (как в Excel) на всю кровлю разом;
  • «Один зонт (подробно)» — быстрый ввод («вз 500х1000 8017 2шт»), конструкция
    (панели/лапки/клёпки), себестоимость металла, история прошлых продаж.
"""
import json
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_calc.tools import vent_hood as V

STANDARD_THICKNESS = 0.65

_QTY_RE = re.compile(r"(\d+)\s*шт\b", re.I)
_SIZE_RE = re.compile(r"(\d{2,5})\s*[хx×*]\s*(\d{2,5})", re.I)
_SHAFT_RE = re.compile(r"шахт\w*\s*[:=]?\s*(\d{2,5})\s*[хx×*]\s*(\d{2,5})", re.I)
_THICK_RE = re.compile(r"(?<![\d.,])(\d[.,]\d{1,2})\s*(?:мм)?(?![\d.,])")
_RAL_RE = re.compile(r"(?:рал|ral)\s*-?\s*(\d{4})\b", re.I)
_RAL4_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")
_ZINC_RE = re.compile(r"\b(цинк|оцинк\w*|оц)\b", re.I)
_SVES_RE = re.compile(r"свес\w*\s*[:=]?\s*(\d{3})\b", re.I)
_VENT_MARKER_RE = re.compile(r"(?:^|\b)(вз|вш|зонт|вентзонт|вентшахт\w*)\b", re.I)


def _find_coating(env, text):
    """Найти покрытие (pmk.dobor.coating) по RAL-коду, «цинк» или названию цвета."""
    Coating = env["pmk.dobor.coating"]
    low = (text or "").lower().replace("ё", "е")
    m = _RAL_RE.search(low)
    if m:
        rec = Coating.search([("ral_code", "ilike", m.group(1))], limit=1)
        if rec:
            return rec
    if _ZINC_RE.search(low):
        rec = Coating.search(["|", ("ral_code", "=", False), ("ral_code", "=", "")], limit=1)
        if rec:
            return rec
    cleaned = _SIZE_RE.sub(" ", low)
    for code in _RAL4_RE.findall(cleaned):
        rec = Coating.search([("ral_code", "ilike", code)], limit=1)
        if rec:
            return rec
    for rec in Coating.search([]):
        cname = (rec.name or "").lower().replace("ё", "е")
        for word in re.findall(r"[а-яa-z]{4,}", cname):
            if word in low:
                return rec
    return Coating.browse()


def _find_sheet(env, text):
    """Найти оцинкованный лист по толщине из текста (или стандарт 0,65 мм)."""
    Sheet = env["pmk.metal.sheet"]
    m = _THICK_RE.search(text or "")
    if m:
        thick = float(m.group(1).replace(",", "."))
        rec = Sheet.search([("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", thick)], limit=1)
        if rec:
            return rec
    return Sheet.search(
        [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", STANDARD_THICKNESS)], limit=1
    )


def _parse_vent_text(env, text):
    """Разобрать «вз 500х1000 8017 2шт» или полное название «Вентзонт 1300×800 мм (шахта 1000×500 мм)…».
    → (vals, error)."""
    src = (text or "").strip()
    if not src:
        return {}, _("пустая строка")
    vals = {}
    m_qty = _QTY_RE.search(src)
    if m_qty:
        vals["qty"] = int(m_qty.group(1))
    m_sves = _SVES_RE.search(src)
    if m_sves:
        sv = int(m_sves.group(1))
        if V.SVES_MIN <= sv <= V.SVES:
            vals["sves"] = sv

    m_shaft = _SHAFT_RE.search(src)
    m_size = m_shaft or _SIZE_RE.search(src)
    if not m_size:
        return {}, _("не указан размер шахты (например, 500х1000)")
    a, b = int(m_size.group(1)), int(m_size.group(2))
    vals["width"], vals["length"] = (a, b) if a <= b else (b, a)

    sheet = _find_sheet(env, src)
    if sheet:
        vals["sheet_id"] = sheet.id
    coating = _find_coating(env, src)
    if coating:
        vals["coating_id"] = coating.id
    return vals, ""


def _vent_sheet_cost(env, sheet, coating, sheet_1250_m, day):
    """Себестоимость листа (₽) на 1 зонт по актуальным прайсам (м² = пог. м × 1,25)."""
    if not sheet or not sheet_1250_m:
        return 0.0
    area_m2 = sheet_1250_m * 1.25
    target = sheet
    if coating and (coating.ral_code or "").strip():
        painted = env["pmk.metal.sheet"].search(
            [("sheet_type", "ilike", "Окрашен"), ("thickness_mm", "=", sheet.thickness_mm)], limit=1
        )
        if painted and painted.product_tmpl_id:
            target = painted
    tmpl = target.product_tmpl_id
    if not tmpl:
        return 0.0
    seller = tmpl._pmk_find_seller(day)
    if not seller:
        return 0.0
    if tmpl._pmk_is_sqm():
        return round(area_m2 * seller.price_discounted, 2)
    mass_kg = area_m2 * (target.mass_per_sqm or 0.0)
    per_unit = target._pmk_mass_per_unit(tmpl)
    if per_unit:
        return round(mass_kg * (seller.price_discounted / per_unit), 2)
    return 0.0


def _vent_total_cost_and_mass(env, sheet, coating, spec_dict, day):
    """Полная себестоимость материалов (₽) и масса (кг) на 1 зонт:
    лист 1250 + лапки (по Нормативам зонтов pmk.vent.settings) + клёпки (если задана цена)."""
    sheet_cost = _vent_sheet_cost(env, sheet, coating, spec_dict.get("sheet_1250_m", 0.0), day)
    settings = env["pmk.vent.settings"]._get_current(day)
    _area, lapka_mass, lapka_cost = settings._lapka_metrics(day)
    klepka_cost = settings._klepka_unit_cost(day)
    n_lapki = spec_dict.get("lapki", 0) or 0
    n_klepki = spec_dict.get("klepki", 0) or 0
    total_cost = round(sheet_cost + n_lapki * lapka_cost + n_klepki * klepka_cost, 2)
    total_mass = round((spec_dict.get("mass_net_kg", 0.0) or 0.0) + n_lapki * lapka_mass, 1)
    return total_cost, total_mass, round(n_lapki * lapka_cost, 2)


def _vent_invoice_name(width, length, sves, sheet, coating):
    """Наименование зонта в печатную форму счёта (начинается с «Вентзонт», чтобы
    Odoo sol_product_many2one не срезал префикс «Зонт вентиляционный»)."""
    sv2 = 2 * int(round(sves or V.SVES))
    hood_size = "%d × %d" % (length + sv2, width + sv2)
    shaft_size = "%d × %d" % (length, width)
    parts = ["Вентзонт %s мм (шахта %s мм)" % (hood_size, shaft_size)]
    if sheet and sheet.thickness_mm:
        thick = ("%g" % sheet.thickness_mm).replace(".", ",")
        parts.append("%s мм" % thick)
    parts.append(coating.name if coating else "без покрытия")
    return ", ".join(parts)


class VentInvoiceWizard(models.TransientModel):
    _name = "pmk.vent.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("markup_coef",)
    _description = "Подбор зонтов вентиляционных в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")

    mode = fields.Selection(
        [("batch", "Партия (таблица)"), ("single", "Один зонт (подробно)")],
        string="Режим ввода", required=True, default="batch",
    )

    # Общие параметры (металл, цвет, свес) — работают в обоих режимах
    sheet_id = fields.Many2one(
        "pmk.metal.sheet", "Металл (толщина)",
        domain=[("sheet_type", "=", "Оцинкованный")],
        default=lambda self: self._default_sheet(),
    )
    @api.model
    def _default_coating_id(self):
        Coating = self.env["pmk.dobor.coating"]
        zinc = Coating.search([("name", "ilike", "Цинк")], limit=1)
        return zinc.id if zinc else Coating.search([], order="id asc", limit=1).id

    coating_id = fields.Many2one("pmk.dobor.coating", "Цвет / покрытие", default=_default_coating_id)
    show_all_colors = fields.Boolean(
        "Все цвета", default=False,
        help="Выкл. — только избранные цвета; Вкл. — весь справочник RAL.",
    )
    sves = fields.Integer("Свес, мм", required=True, default=150)
    markup_coef = fields.Float(
        "Коэф.", digits=(6, 2), default=lambda self: self._default_markup_coef(),
        help="Коэффициент наценки к себестоимости металла (например, 1,8 или 2,0). "
             "Если > 0 — цена за шт подставляется автоматически (можно поправить руками).",
    )

    # ── Режим «Партия (таблица)» (быстрый OWL-грид pmk_vent_batch_grid) ─
    batch_json = fields.Text("Партия (JSON)", default="[]")
    line_ids = fields.One2many(
        "pmk.vent.invoice.wizard.line", "wizard_id", "Размеры шахт",
        default=lambda self: self._default_lines(),
    )
    total_qty = fields.Integer("Всего, шт", compute="_compute_totals")
    total_sheet_m = fields.Float("Лист 1250, м", digits=(10, 2), compute="_compute_totals")
    total_mass_kg = fields.Float("Масса, кг", digits=(10, 1), compute="_compute_totals")
    total_metal_cost = fields.Float("Металл, ₽", digits=(12, 2), compute="_compute_totals")
    amount_total = fields.Float("Итого, ₽", digits=(12, 2), compute="_compute_totals")

    # ── Режим «Один зонт (подробно)» ────────────────────────────────────
    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «вз 500х1000 8017 2шт» или «зонт 700х1200 0,65 цинк».",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)
    width = fields.Integer("Ширина шахты, мм", default=500)
    length = fields.Integer("Длина шахты, мм", default=1000)
    qty = fields.Integer("Количество, шт", default=1)
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_single_price", store=True, readonly=False,
    )

    name = fields.Char("Наименование в счёт", compute="_compute_single_preview")
    hood_size = fields.Char("Габарит зонта, мм", compute="_compute_single_preview")
    details_summary = fields.Char("Конструкция", compute="_compute_single_preview")
    sheet_1250_m = fields.Float("Лист 1250, пог. м", digits=(10, 2), compute="_compute_single_preview")
    mass_net_kg = fields.Float("Масса деталей, кг", digits=(10, 1), compute="_compute_single_preview")
    metal_cost = fields.Float("Металл (себест.), ₽", digits=(12, 2), compute="_compute_single_preview")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_single_total")
    warning = fields.Char("Внимание", compute="_compute_single_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_single_history")

    def _default_sheet(self):
        return self.env["pmk.metal.sheet"].search(
            [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", STANDARD_THICKNESS)],
            limit=1,
        ).id

    def _default_markup_coef(self):
        order_id = self.env.context.get("default_order_id")
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        return self.env["pmk.vent.settings"]._get_current(day).default_markup_coef or 3.2

    def _default_lines(self):
        ctx = self.env.context
        if ctx.get("default_line_id"):
            return [Command.create({
                "width": ctx.get("default_width") or 500,
                "length": ctx.get("default_length") or 1000,
                "qty": ctx.get("default_qty") or 1,
                "price_unit": ctx.get("default_price_unit") or 0.0,
            })]
        return [Command.create({"width": 0, "length": 0, "qty": 1})]

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        vals, err = _parse_vent_text(self.env, self.quick_text)
        if err:
            self.parse_error = err
            return
        self.parse_error = False
        for key in ("width", "length", "sves", "sheet_id", "coating_id", "qty"):
            if vals.get(key):
                setattr(self, key, vals[key])

    @api.onchange("width", "length")
    def _onchange_sides(self):
        if self.width and self.length and 0 < self.length < self.width:
            self.width, self.length = self.length, self.width

    @api.depends("line_ids.qty", "line_ids.sheet_1250_m", "line_ids.mass_net_kg",
                 "line_ids.metal_cost", "line_ids.price_total")
    def _compute_totals(self):
        for w in self:
            valid = w.line_ids.filtered(lambda l: l.width and l.length and not l.error)
            w.total_qty = sum(valid.mapped("qty"))
            w.total_sheet_m = round(sum(l.sheet_1250_m * (l.qty or 0) for l in valid), 2)
            w.total_mass_kg = round(sum(l.mass_net_kg * (l.qty or 0) for l in valid), 1)
            w.total_metal_cost = round(sum(l.metal_cost * (l.qty or 0) for l in valid), 2)
            w.amount_total = round(sum(valid.mapped("price_total")), 2)

    @api.depends("width", "length", "sves", "sheet_id", "coating_id", "qty")
    def _compute_single_preview(self):
        for w in self:
            w.name = ""
            w.hood_size = ""
            w.details_summary = ""
            w.sheet_1250_m = 0.0
            w.mass_net_kg = 0.0
            w.metal_cost = 0.0
            w.warning = ""
            if not (w.width and w.length):
                continue
            a, b = (w.width, w.length) if w.width <= w.length else (w.length, w.width)
            sves = float(w.sves or V.SVES)
            try:
                g = V.hood(a, b, sves)
                color = (w.coating_id.ral_code or "").strip() or None if w.coating_id else None
                thick = w.sheet_id.thickness_mm if w.sheet_id else STANDARD_THICKNESS
                s = V.spec(g, thick, color)
            except ValueError as e:
                w.warning = str(e)
                continue

            sv2 = 2 * int(round(sves))
            w.hood_size = "%d × %d мм" % (b + sv2, a + sv2)
            w.details_summary = _("%(p)d пан. · %(l)d лапок · %(k)d клёпок",
                                  p=s["panels"], l=s["lapki"], k=s["klepki"])
            w.sheet_1250_m = s["sheet_1250_m"]
            day = (fields.Date.to_date(w.order_id.date_order)
                   if w.order_id and w.order_id.date_order
                   else fields.Date.context_today(self))
            cost, total_mass, _lapki_cost = _vent_total_cost_and_mass(
                self.env, w.sheet_id, w.coating_id, s, day
            )
            w.mass_net_kg = total_mass
            w.metal_cost = cost
            w.name = _vent_invoice_name(a, b, sves, w.sheet_id, w.coating_id)
            notes = []
            if not w.coating_id:
                notes.append(_("выберите цвет / покрытие (цинк или RAL)"))
            if not cost:
                notes.append(_("нет цены листа в прайсах — цену впишите руками"))
            w.warning = "; ".join(notes)

    @api.depends("metal_cost", "markup_coef")
    def _compute_single_price(self):
        for w in self:
            if w.markup_coef and w.markup_coef > 0 and w.metal_cost:
                raw = w.metal_cost * w.markup_coef
                w.price_unit = float(int(raw) + (1 if raw > int(raw) else 0))

    @api.depends("price_unit", "qty")
    def _compute_single_total(self):
        for w in self:
            w.price_total = round((w.price_unit or 0.0) * (w.qty or 0), 2)

    @api.depends("width", "length")
    def _compute_single_history(self):
        for w in self:
            if not (w.width and w.length):
                w.history = ""
                continue
            a, b = (w.width, w.length) if w.width <= w.length else (w.length, w.width)
            self.env.cr.execute("""
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND l.name ~* '(вентзонт|зонт)'
                   AND (l.name ~* %s OR l.name ~* %s)
                 ORDER BY o.date_order DESC LIMIT 3
            """, (r"%d\s*[хx×*]\s*%d" % (b, a), r"%d\s*[хx×*]\s*%d" % (a, b)))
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

    def _save_lines(self):
        self.ensure_one()
        if not self.coating_id:
            raise UserError(_(
                "Выберите покрытие (цвет RAL или Цинк) — зонты без покрытия в счёт не добавляются."
            ))
        tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите корректные размеры вентшахты."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
            }
            if self.line_id:
                vent_vals = {
                    "width": min(self.width, self.length),
                    "length": max(self.width, self.length),
                    "sves": self.sves,
                    "qty": self.qty,
                    "price_unit": self.price_unit,
                }
                if self.sheet_id:
                    vent_vals["sheet_id"] = self.sheet_id.id
                if self.coating_id:
                    vent_vals["coating_id"] = self.coating_id.id
                self.line_id._pmk_update_from_picker(vals, vent_vals=vent_vals)
            else:
                self.order_id.write({"order_line": [Command.create(vals)]})
            return

        # Режим «Партия (таблица)» — читаем из быстрого грида batch_json
        try:
            raw_rows = json.loads(self.batch_json or "[]")
        except Exception:
            raw_rows = []
        valid = []
        errors = []
        sves = float(self.sves or V.SVES)
        for idx, r in enumerate(raw_rows or [], start=1):
            w = int(r.get("width") or 0)
            l = int(r.get("length") or 0)
            if not (w > 0 and l > 0):
                continue
            a, b = (w, l) if w <= l else (l, w)
            try:
                V.hood(a, b, sves)
            except ValueError as e:
                errors.append(_("Строка %d (%d×%d): %s") % (idx, a, b, e))
                continue
            valid.append({
                "name": _vent_invoice_name(a, b, sves, self.sheet_id, self.coating_id),
                "qty": max(1, int(r.get("qty") or 1)),
                "price_unit": float(r.get("price_unit") or 0.0),
            })
        if errors:
            raise UserError("\n".join(errors))
        if not valid:
            raise UserError(_("Введите хотя бы один размер шахты (ширину и длину)."))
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

    @api.model
    def pmk_preview_batch(self, rows, sheet_id, coating_id, sves, order_id=False):
        """Фоновый расчёт листа 1250, массы и себестоимости металла для быстрого грида."""
        sheet = self.env["pmk.metal.sheet"].browse(sheet_id) if sheet_id else self.env["pmk.metal.sheet"]
        coating = self.env["pmk.dobor.coating"].browse(coating_id) if coating_id else self.env["pmk.dobor.coating"]
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        sves_f = float(sves or V.SVES)
        sv2 = 2 * int(round(sves_f))
        color = (coating.ral_code or "").strip() or None if coating else None
        thick = sheet.thickness_mm if sheet else STANDARD_THICKNESS
        out = []
        for r in rows or []:
            uid = r.get("uid")
            w = int(r.get("width") or 0)
            l = int(r.get("length") or 0)
            if not (w > 0 and l > 0):
                out.append({"uid": uid, "hood_size": "", "sheet_1250_m": 0.0,
                            "mass_net_kg": 0.0, "metal_cost": 0.0, "error": ""})
                continue
            a, b = (w, l) if w <= l else (l, w)
            try:
                g = V.hood(a, b, sves_f)
                s = V.spec(g, thick, color)
            except ValueError as e:
                out.append({"uid": uid, "hood_size": "", "sheet_1250_m": 0.0,
                            "mass_net_kg": 0.0, "metal_cost": 0.0, "error": str(e)})
                continue
            cost, total_mass, _lapki_cost = _vent_total_cost_and_mass(
                self.env, sheet, coating, s, day
            )
            out.append({
                "uid": uid,
                "hood_size": "%d × %d" % (b + sv2, a + sv2),
                "sheet_1250_m": s["sheet_1250_m"],
                "mass_net_kg": total_mass,
                "metal_cost": cost,
                "error": "",
            })
        return out

    def action_add_to_invoice(self):
        self._save_lines()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._save_lines()
        return {
            "type": "ir.actions.act_window",
            "name": _("Зонты вентиляционные"),
            "res_model": "pmk.vent.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "single",
                "default_sheet_id": self.sheet_id.id,
                "default_coating_id": self.coating_id.id,
                "default_sves": self.sves,
            },
        }


class VentInvoiceWizardLine(models.TransientModel):
    _name = "pmk.vent.invoice.wizard.line"
    _description = "Строка подбора зонта вентиляционного"
    _order = "id"

    wizard_id = fields.Many2one("pmk.vent.invoice.wizard", required=True, ondelete="cascade")
    width = fields.Integer("Ширина, мм")
    length = fields.Integer("Длина, мм")
    qty = fields.Integer("Кол-во", default=1, required=True)
    price_unit = fields.Float("Цена, ₽", digits=(12, 2))

    hood_size = fields.Char("Зонт, мм", compute="_compute_calc")
    sheet_1250_m = fields.Float("Лист, м", digits=(10, 2), compute="_compute_calc")
    mass_net_kg = fields.Float("Масса, кг", digits=(10, 1), compute="_compute_calc")
    metal_cost = fields.Float("Металл, ₽", digits=(12, 2), compute="_compute_calc")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_price_total")
    invoice_name = fields.Char("Наименование", compute="_compute_calc")
    error = fields.Char("Ошибка", compute="_compute_calc")

    @api.onchange("width", "length")
    def _onchange_sides(self):
        if self.width and self.length and 0 < self.length < self.width:
            self.width, self.length = self.length, self.width

    @api.depends("width", "length", "wizard_id.sheet_id", "wizard_id.coating_id", "wizard_id.sves")
    def _compute_calc(self):
        for row in self:
            row.hood_size = ""
            row.sheet_1250_m = 0.0
            row.mass_net_kg = 0.0
            row.metal_cost = 0.0
            row.invoice_name = ""
            row.error = ""
            if not (row.width and row.length):
                continue
            a, b = (row.width, row.length) if row.width <= row.length else (row.length, row.width)
            w = row.wizard_id
            sves = float(w.sves or V.SVES)
            try:
                g = V.hood(a, b, sves)
                color = (w.coating_id.ral_code or "").strip() or None if w.coating_id else None
                thick = w.sheet_id.thickness_mm if w.sheet_id else STANDARD_THICKNESS
                s = V.spec(g, thick, color)
            except ValueError as e:
                row.error = str(e)
                continue

            sv2 = 2 * int(round(sves))
            row.hood_size = "%d × %d" % (b + sv2, a + sv2)
            row.sheet_1250_m = s["sheet_1250_m"]
            day = (fields.Date.to_date(w.order_id.date_order)
                   if w.order_id and w.order_id.date_order
                   else fields.Date.context_today(self))
            cost, total_mass, _lapki_cost = _vent_total_cost_and_mass(
                self.env, w.sheet_id, w.coating_id, s, day
            )
            row.mass_net_kg = total_mass
            row.metal_cost = cost
            row.invoice_name = _vent_invoice_name(a, b, sves, w.sheet_id, w.coating_id)

    @api.depends("price_unit", "qty")
    def _compute_price_total(self):
        for row in self:
            row.price_total = round((row.price_unit or 0.0) * (row.qty or 0), 2)


class SaleOrderVentPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "vent",
            "label": _("Зонт вентиляционный"),
            "icon": "fa-home",
            "method": "action_pmk_add_vent_wizard",
        })
        return items

    def action_pmk_add_vent_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Зонты вентиляционные"),
            "res_model": "pmk.vent.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }


class SaleOrderLineVentPicker(models.Model):
    _inherit = "sale.order.line"

    def _pmk_try_expand_vent_text(self, text):
        src = (text or "").strip()
        if not src or ((src.startswith("Вентзонт ") or src.startswith("Зонт вентиляционный ")) and "шахта" in src):
            return None
        if not _VENT_MARKER_RE.search(src):
            return None
        vals, err = _parse_vent_text(self.env, src)
        if err or not (vals.get("width") and vals.get("length")):
            return None
        a, b = vals["width"], vals["length"]
        sves = float(vals.get("sves") or V.SVES)
        try:
            V.hood(a, b, sves)
        except ValueError:
            return None
        sheet = self.env["pmk.metal.sheet"].browse(vals["sheet_id"]) if vals.get("sheet_id") else False
        coating = self.env["pmk.dobor.coating"].browse(vals["coating_id"]) if vals.get("coating_id") else False
        if not coating:
            raise UserError(_(
                "Укажите покрытие для вентзонта (например, «цинк» или «рал8017») — "
                "зонты без покрытия в счёт не добавляются."
            ))
        return {
            "name": _vent_invoice_name(a, b, sves, sheet, coating),
            "qty": vals.get("qty"),
        }

    def _pmk_apply_vent_expansion(self, info, drop_temp_tmpl=None):
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        self.name = info["name"]
        if vent_tmpl:
            self.product_template_id = vent_tmpl
            self.product_id = vent_tmpl.product_variant_id
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if drop_temp_tmpl and drop_temp_tmpl.id and (not vent_tmpl or drop_temp_tmpl.id != vent_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            if custom_cat and drop_temp_tmpl.categ_id == custom_cat and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_vent_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        if vent_tmpl and tmpl.id == vent_tmpl.id:
            return
        info = self._pmk_try_expand_vent_text(tmpl.name)
        if info:
            self._pmk_apply_vent_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_vent_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        info = self._pmk_try_expand_vent_text(self.name)
        if info:
            self._pmk_apply_vent_expansion(info)

    @api.depends("product_id")
    def _compute_name(self):
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: vent_tmpl
            and (l.product_id.product_tmpl_id == vent_tmpl or l.product_template_id == vent_tmpl)
            and l.name and (l.name.startswith("Вентзонт ") or l.name.startswith("Зонт вентиляционный "))
        )
        super(SaleOrderLineVentPicker, self - keep)._compute_name()

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        if not vent_tmpl:
            return
        for line in self:
            if (line.product_template_id == vent_tmpl
                    or line.product_id.product_tmpl_id == vent_tmpl):
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        if vent_tmpl and (self.product_template_id == vent_tmpl
                          or self.product_id.product_tmpl_id == vent_tmpl):
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_mode": "single",
                "default_qty": max(1, int(round(self.product_uom_qty or 1))),
                "default_price_unit": self.price_unit or 0.0,
            }
            vent_line = getattr(self, "pmk_vent_line_id", False)
            if vent_line:
                if vent_line.width:
                    ctx["default_width"] = int(vent_line.width)
                if vent_line.length:
                    ctx["default_length"] = int(vent_line.length)
                if vent_line.sves:
                    ctx["default_sves"] = int(vent_line.sves)
                if vent_line.sheet_id:
                    ctx["default_sheet_id"] = vent_line.sheet_id.id
                if vent_line.coating_id:
                    ctx["default_coating_id"] = vent_line.coating_id.id
            if self.name:
                vals, err = _parse_vent_text(self.env, self.name)
                if not err and vals:
                    for key in ("width", "length", "sves", "sheet_id", "coating_id"):
                        if vals.get(key) and ("default_" + key) not in ctx:
                            ctx["default_" + key] = vals[key]
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры зонта вентиляционного"),
                "res_model": "pmk.vent.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()
