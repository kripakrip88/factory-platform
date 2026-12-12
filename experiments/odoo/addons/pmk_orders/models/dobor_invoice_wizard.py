# -*- coding: utf-8 -*-
"""Быстрый подбор доборных элементов (ДЭ) прямо из счёта покупателю (2026-12-11).

Два режима в одном окне (переключатель сверху):
  • «Партия (таблица)» — общие Металл (толщина), Цвет/покрытие, Длина планки и Коэф. в шапке
    + быстрый OWL-грид (наименование, развёртка «250» или полки «20+150+30», длина, кол-во, цена);
  • «Один элемент (подробно)» — быстрый ввод («отлив 20+150+30 L2000 8017 10шт»),
    завальцовки, расчёт полос из листа 1250 (compute_dobor), себестоимость металла и история продаж.
"""
import json
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_calc.models.dobor import STEEL_DENSITY_FACTOR, compute_dobor
from odoo.addons.pmk_calc.tools.dobor_cut import MAX_LEN, SHEET_W

from .vent_invoice_wizard import _find_coating

STANDARD_DOBOR_THICKNESS = 0.45
STANDARD_PLANK_LEN = 2500

_QTY_RE = re.compile(r"(\d+)\s*шт\b", re.I)
_LEN_RE = re.compile(r"(?:[LlЛл]\s*=?\s*|длин\w*\s*[:=]?\s*)(\d{3,4})\b", re.I)
_DEV_EXPR_RE = re.compile(r"(\d+(?:[.,]\d+)?(?:\s*\+\s*\d+(?:[.,]\d+)?)+)")
_THICK_RE = re.compile(r"(?<![\d.,])(\d[.,]\d{1,2})\s*(?:мм)?(?![\d.,])")
_DOBOR_MARKER_RE = re.compile(
    r"(?:^|\b)(дэ|отлив\w*|парапет\w*|кон[её]к\w*|уголок\w*|планк\w*|капельник\w*|ендов\w*|нащельник\w*|торцев\w*)\b",
    re.I,
)


def _parse_dev_expr(raw):
    """Разобрать развёртку: «250» → (250.0, 0, []), «20+150+30» → (200.0, 2, [20, 150, 30])."""
    src = (str(raw or "")).strip().replace(",", ".")
    if not src:
        return 0.0, 0, []
    if "+" in src:
        parts = [p.strip() for p in src.split("+") if p.strip()]
        nums = []
        for p in parts:
            try:
                v = float(p)
            except ValueError:
                return 0.0, 0, []
            if v <= 0:
                return 0.0, 0, []
            nums.append(v)
        return round(sum(nums), 1), max(0, len(nums) - 1), nums
    try:
        v = float(re.sub(r"\s+", "", src))
        return (round(v, 1), 0, [v]) if v > 0 else (0.0, 0, [])
    except ValueError:
        return 0.0, 0, []


def _find_dobor_sheet(env, text):
    """Найти оцинкованный лист по толщине из текста (или стандарт 0,5 мм)."""
    Sheet = env["pmk.metal.sheet"]
    m = _THICK_RE.search(text or "")
    if m:
        thick = float(m.group(1).replace(",", "."))
        rec = Sheet.search([("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", thick)], limit=1)
        if rec:
            return rec
    return Sheet.search(
        [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", STANDARD_DOBOR_THICKNESS)], limit=1
    )


def _dobor_sheet_price_sqm(env, sheet, coating, day):
    """Цена листа за 1 м² (₽) на дату day (учитывает окрашенный лист, если задан RAL)."""
    if not sheet:
        return 0.0, 0.0
    target = sheet
    if coating and (coating.ral_code or "").strip():
        painted = env["pmk.metal.sheet"].search(
            [("sheet_type", "ilike", "Окрашен"), ("thickness_mm", "=", sheet.thickness_mm)], limit=1
        )
        if painted and painted.product_tmpl_id:
            target = painted
    mps = target.mass_per_sqm or (target.thickness_mm or STANDARD_DOBOR_THICKNESS) * STEEL_DENSITY_FACTOR
    tmpl = target.product_tmpl_id
    if not tmpl:
        return 0.0, mps
    seller = tmpl._pmk_find_seller(day)
    if not seller:
        return 0.0, mps
    if tmpl._pmk_is_sqm():
        return seller.price_discounted, mps
    per_unit = target._pmk_mass_per_unit(tmpl)
    if per_unit:
        return mps * (seller.price_discounted / per_unit), mps
    return 0.0, mps


def _dobor_calc_one(env, dev_mm, length_mm, sheet, coating, day, hems=0):
    """Расчёт одного доборного элемента (площадь, масса, себестоимость листа, полос из 1250)."""
    flanges = [{"len": dev_mm}] if dev_mm > 0 else []
    price_sqm, mps = _dobor_sheet_price_sqm(env, sheet, coating, day)
    c = compute_dobor(
        flanges=flanges,
        hem_left=hems >= 1,
        hem_right=hems >= 2,
        hem_len=10.0,
        mass_per_sqm=mps,
        plank_length=length_mm,
        qty=1,
        coil_width=SHEET_W,
    )
    cost = round(c["area_one"] * price_sqm, 2) if price_sqm > 0 else 0.0
    return {
        "developed": round(c["developed_width"], 1),
        "area_one": round(c["area_one"], 4),
        "mass_one": round(c["weight_one"], 2),
        "metal_cost": cost,
        "strips": c["strips"],
        "strip_waste": round(c["strip_waste"], 0),
    }


def _dobor_invoice_name(title, dev_mm, length_mm, sheet, coating, dev_expr=""):
    """Наименование в печатную форму счёта (никогда не начинается с «Доборный элемент»,
    чтобы Odoo sol_product_many2one не срезал префикс)."""
    head = (title or "").strip() or "Планка доборная"
    if head.lower().startswith("доборный элемент"):
        head = "Планка доборная" + head[len("доборный элемент"):]
    dev_str = ("%g" % dev_mm).replace(".", ",")
    len_str = "%d" % int(round(length_mm))
    if dev_expr and "+" in dev_expr:
        dim = "%s мм (разв. %s мм: %s)" % (len_str, dev_str, dev_expr.replace(" ", ""))
    else:
        dim = "%s мм (разв. %s мм)" % (len_str, dev_str)
    parts = ["%s %s" % (head, dim)]
    if sheet and sheet.thickness_mm:
        thick = ("%g" % sheet.thickness_mm).replace(".", ",")
        parts.append("%s мм" % thick)
    parts.append(coating.name if coating else "Цинк")
    return ", ".join(parts)


def _parse_dobor_text(env, text):
    """Разобрать «отлив 20+150+30 L2000 8017 10шт» или «Отлив 2000 мм (разв. 250 мм), 0,5 мм, RAL 8017»."""
    src = (text or "").strip()
    if not src:
        return {}, _("пустая строка")
    vals = {}

    m_qty = _QTY_RE.search(src)
    if m_qty:
        vals["qty"] = int(m_qty.group(1))

    # Развёртка в скобках из готового названия («разв. 250 мм: 20+150+30»)
    m_razv = re.search(r"разв\w*\.?\s*(\d+(?:[.,]\d+)?)\s*мм(?:\s*:\s*([\d+.,]+))?", src, re.I)
    if m_razv:
        vals["dev_expr"] = m_razv.group(2) or m_razv.group(1)
        m_l = re.search(r"(\d{3,4})\s*мм\s*\(", src, re.I)
        if m_l:
            vals["plank_length"] = int(m_l.group(1))
        title_part = src.split(m_l.group(0))[0].strip() if m_l else ""
        if title_part:
            vals["title"] = title_part
    else:
        m_expr = _DEV_EXPR_RE.search(src)
        if m_expr:
            vals["dev_expr"] = m_expr.group(1).replace(" ", "")
        m_len = _LEN_RE.search(src)
        if m_len:
            vals["plank_length"] = int(m_len.group(1))
        # Если развёртка одним числом (например «отлив 250 2000 8017»)
        if "dev_expr" not in vals:
            cleaned = _QTY_RE.sub(" ", src)
            cleaned = _LEN_RE.sub(" ", cleaned)
            cleaned = _THICK_RE.sub(" ", cleaned)
            cleaned = re.sub(r"(?:рал|ral)\s*-?\s*\d{4}\b", " ", cleaned, flags=re.I)
            nums = [int(n) for n in re.findall(r"(?<!\d)(\d{2,4})(?!\d)", cleaned)
                    if not (len(n) == 4 and int(n) >= 1000 and _find_coating(env, "ral " + n))]
            if nums:
                vals["dev_expr"] = str(nums[0])
                if "plank_length" not in vals and len(nums) >= 2 and 100 <= nums[1] <= int(MAX_LEN):
                    vals["plank_length"] = nums[1]

        # Наименование — первые слова до первого числа
        m_title = re.match(r"^(?:дэ\s+)?([а-яa-zё][а-яa-zё\s\-]{1,40}?)(?=\s+\d|\s*$)", src, re.I)
        if m_title:
            vals["title"] = m_title.group(1).strip().capitalize()

    if not vals.get("dev_expr"):
        return {}, _("не указана развёртка (например, 250 или 20+150+30)")

    sheet = _find_dobor_sheet(env, src)
    if sheet:
        vals["sheet_id"] = sheet.id
    coating = _find_coating(env, src)
    if coating:
        vals["coating_id"] = coating.id
    return vals, ""


class DoborInvoiceWizard(models.TransientModel):
    _name = "pmk.dobor.invoice.wizard"
    _description = "Подбор доборных элементов в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")

    mode = fields.Selection(
        [("batch", "Партия (таблица)"), ("single", "Один элемент (подробно)")],
        string="Режим ввода", required=True, default="batch",
    )

    # Общие параметры партии (металл, цвет, длина планки, коэф.)
    sheet_id = fields.Many2one(
        "pmk.metal.sheet", "Металл (толщина)",
        domain=[("sheet_type", "=", "Оцинкованный")],
        default=lambda self: self._default_sheet(),
    )
    coating_id = fields.Many2one("pmk.dobor.coating", "Цвет / покрытие")
    show_all_colors = fields.Boolean(
        "Все цвета", default=False,
        help="Выкл. — только избранные цвета; Вкл. — весь справочник RAL.",
    )
    plank_length = fields.Integer(
        "Длина планки, мм", required=True, default=STANDARD_PLANK_LEN,
        help="Стандартная длина планки (до 2500 мм). В таблице можно поменять для отдельной строки.",
    )
    markup_coef = fields.Float(
        "Коэф.", digits=(6, 2), default=0.0,
        help="Коэффициент наценки к себестоимости металла (например, 1,8 или 2,0). "
             "Формула: металл × коэф. + цена за гиб × гибы.",
    )
    bend_price = fields.Float(
        "Цена за гиб, ₽", digits=(8, 2), default=0.0,
        help="Стоимость одного гиба (₽). Прибавляется к цене: металл × коэф. + цена за гиб × кол-во гибов.",
    )

    # ── Режим «Партия (таблица)» (OWL-грид pmk_dobor_batch_grid) ─────────
    batch_json = fields.Text("Партия (JSON)", default="[]")

    # ── Режим «Один элемент (подробно)» ──────────────────────────────────
    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «отлив 20+150+30 L2500 8017 10шт» или «парапет 350 2500 7024 5шт».",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)
    title = fields.Char("Наименование", default="Отлив")
    dev_expr = fields.Char(
        "Развёртка / полки, мм", default="250",
        help="Общая ширина развёртки («250») или сумма полок («20+150+30»).",
    )
    hems = fields.Selection(
        [("0", "Без завальцовки"), ("1", "1 сторона (+10 мм)"), ("2", "2 стороны (+20 мм)")],
        string="Завальцовка", default="0", required=True,
    )
    bends_count = fields.Integer(
        "Кол-во гибов", default=0,
        help="Подставляется сам при вводе полок («20+150+30» → 2 гиба + завальцовки), можно поправить руками.",
    )
    qty = fields.Integer("Количество, шт", default=1)
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_single_price", store=True, readonly=False,
    )

    name = fields.Char("Наименование в счёт", compute="_compute_single_preview")
    developed_mm = fields.Float("Развёртка итого, мм", digits=(10, 1), compute="_compute_single_preview")
    strips_info = fields.Char("Раскрой из листа 1250", compute="_compute_single_preview")
    area_one = fields.Float("Площадь 1 шт, м²", digits=(10, 3), compute="_compute_single_preview")
    mass_one = fields.Float("Масса 1 шт, кг", digits=(10, 2), compute="_compute_single_preview")
    metal_cost = fields.Float("Металл (себест.), ₽", digits=(12, 2), compute="_compute_single_preview")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_single_total")
    warning = fields.Char("Внимание", compute="_compute_single_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_single_history")

    def _default_sheet(self):
        return self.env["pmk.metal.sheet"].search(
            [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", STANDARD_DOBOR_THICKNESS)],
            limit=1,
        ).id

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        vals, err = _parse_dobor_text(self.env, self.quick_text)
        if err:
            self.parse_error = err
            return
        self.parse_error = False
        for key in ("title", "dev_expr", "plank_length", "sheet_id", "coating_id", "qty"):
            if vals.get(key):
                setattr(self, key, vals[key])

    @api.onchange("dev_expr", "hems")
    def _onchange_dev_bends(self):
        _dev, bends, _nums = _parse_dev_expr(self.dev_expr)
        hems = int(self.hems or 0)
        if bends or hems:
            self.bends_count = bends + hems

    @api.depends("title", "dev_expr", "hems", "bends_count", "plank_length", "sheet_id", "coating_id")
    def _compute_single_preview(self):
        for w in self:
            w.name = ""
            w.developed_mm = 0.0
            w.strips_info = ""
            w.area_one = 0.0
            w.mass_one = 0.0
            w.metal_cost = 0.0
            w.warning = ""

            dev_base, bends, _nums = _parse_dev_expr(w.dev_expr)
            length = int(w.plank_length or 0)
            if dev_base <= 0 or length <= 0:
                continue
            hems = int(w.hems or 0)
            dev_total = dev_base + hems * 10.0
            if length > MAX_LEN:
                w.warning = _("Длина планки %d мм больше максимума гибки (%d мм).") % (length, int(MAX_LEN))
                continue
            if dev_total > SHEET_W:
                w.warning = _("Развёртка %g мм больше ширины листа (%d мм).") % (dev_total, int(SHEET_W))
                continue

            day = (fields.Date.to_date(w.order_id.date_order)
                   if w.order_id and w.order_id.date_order
                   else fields.Date.context_today(self))
            calc = _dobor_calc_one(self.env, dev_base, length, w.sheet_id, w.coating_id, day, hems=hems)
            w.developed_mm = calc["developed"]
            w.area_one = round(calc["area_one"], 3)
            w.mass_one = calc["mass_one"]
            w.metal_cost = calc["metal_cost"]
            total_bends = w.bends_count or (bends + hems)
            bends_txt = _(" · %d гиб.") % total_bends if total_bends else ""
            w.strips_info = _("%d полос из 1250 мм (остаток %d мм)%s") % (
                calc["strips"], int(calc["strip_waste"]), bends_txt,
            )
            w.name = _dobor_invoice_name(
                w.title, calc["developed"], length, w.sheet_id, w.coating_id,
                dev_expr=(w.dev_expr or "").strip(),
            )
            notes = []
            if not w.coating_id:
                notes.append(_("цвет не выбран — будет «Цинк»"))
            if not calc["metal_cost"]:
                notes.append(_("нет цены листа в прайсах — цену впишите руками"))
            w.warning = "; ".join(notes)

    @api.depends("metal_cost", "markup_coef", "bend_price", "bends_count")
    def _compute_single_price(self):
        for w in self:
            coef = w.markup_coef or 0.0
            b_price = w.bend_price or 0.0
            b_cnt = w.bends_count or 0
            if (coef > 0 and w.metal_cost) or (b_price > 0 and b_cnt > 0):
                raw = (w.metal_cost * coef if coef > 0 else 0.0) + b_price * b_cnt
                w.price_unit = float(int(raw) + (1 if raw > int(raw) else 0))

    @api.depends("price_unit", "qty")
    def _compute_single_total(self):
        for w in self:
            w.price_total = round((w.price_unit or 0.0) * (w.qty or 0), 2)

    @api.depends("title", "dev_expr")
    def _compute_single_history(self):
        for w in self:
            t = (w.title or "").strip()
            if not t:
                w.history = ""
                continue
            self.env.cr.execute("""
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND l.name ILIKE %s
                 ORDER BY o.date_order DESC LIMIT 3
            """, ("%" + t + "%",))
            rows = self.env.cr.fetchall()
            if not rows:
                w.history = _("Похожих продаж не найдено")
            else:
                w.history = "; ".join(
                    "%s ₽ — %s, %s" % (
                        "{:,.0f}".format(price).replace(",", " "),
                        (partner or "")[:28],
                        date.strftime("%m.%Y"),
                    ) for price, date, partner in rows
                )

    @api.model
    def pmk_dobor_coatings(self):
        """Список покрытий (Цинк / RAL) для выпадающего выбора в каждой строке партии."""
        return [
            {"id": c.id, "name": c.name, "ral_code": c.ral_code or ""}
            for c in self.env["pmk.dobor.coating"].search([], order="id asc")
        ]

    @api.model
    def pmk_preview_batch(self, rows, sheet_id, coating_id, default_length, order_id=False):
        """Фоновый расчёт площади, массы и себестоимости листа для быстрого грида доборки.
        Каждая строка может задавать свой coating_id (иначе берётся общий coating_id партии)."""
        sheet = self.env["pmk.metal.sheet"].browse(sheet_id) if sheet_id else self.env["pmk.metal.sheet"]
        default_coating = self.env["pmk.dobor.coating"].browse(coating_id) if coating_id else self.env["pmk.dobor.coating"]
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        def_len = int(default_length or STANDARD_PLANK_LEN)
        price_cache = {}

        def _get_price(row_coat_id):
            cid = int(row_coat_id or 0) or (default_coating.id if default_coating else 0)
            if cid not in price_cache:
                coat = self.env["pmk.dobor.coating"].browse(cid) if cid else self.env["pmk.dobor.coating"]
                price_cache[cid] = _dobor_sheet_price_sqm(self.env, sheet, coat, day)
            return price_cache[cid]

        out = []
        for r in rows or []:
            uid = r.get("uid")
            dev_raw = (r.get("dev_expr") or "").strip()
            if not dev_raw:
                out.append({
                    "uid": uid, "developed": 0.0, "bends": 0, "area_one": 0.0,
                    "mass_one": 0.0, "metal_cost": 0.0, "error": "",
                })
                continue
            dev_mm, bends, _nums = _parse_dev_expr(dev_raw)
            length = int(r.get("length") or 0) or def_len
            if dev_mm <= 0:
                out.append({
                    "uid": uid, "developed": 0.0, "bends": 0, "area_one": 0.0,
                    "mass_one": 0.0, "metal_cost": 0.0,
                    "error": _("развёртка не распознана (напр. 250 или 20+150+30)"),
                })
                continue
            if dev_mm > SHEET_W:
                out.append({
                    "uid": uid, "developed": dev_mm, "bends": bends, "area_one": 0.0,
                    "mass_one": 0.0, "metal_cost": 0.0,
                    "error": _("развёртка > %d мм") % int(SHEET_W),
                })
                continue
            if length > MAX_LEN:
                out.append({
                    "uid": uid, "developed": dev_mm, "bends": bends, "area_one": 0.0,
                    "mass_one": 0.0, "metal_cost": 0.0,
                    "error": _("длина > %d мм") % int(MAX_LEN),
                })
                continue
            price_sqm, mps = _get_price(r.get("coating_id"))
            cut_mm = float(r.get("cut_mm") or 0.0)
            calc_mm = cut_mm if cut_mm > 0 else dev_mm
            area_one = (calc_mm / 1000.0) * (length / 1000.0)
            mass_one = area_one * mps
            cost = round(area_one * price_sqm, 2) if price_sqm > 0 else 0.0
            out.append({
                "uid": uid,
                "developed": round(dev_mm, 1),
                "bends": bends,
                "area_one": round(area_one, 3),
                "mass_one": round(mass_one, 2),
                "metal_cost": cost,
                "error": "",
            })
        return out

    def _save_lines(self):
        self.ensure_one()
        tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите развёртку и длину планки."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
            }
            if self.line_id:
                dobor_vals = {
                    "title": (self.title or self.name or _("Доборный элемент"))[:250],
                    "plank_length": float(self.plank_length or STANDARD_PLANK_LEN),
                    "qty": self.qty,
                    "price_unit": self.price_unit,
                }
                if self.sheet_id:
                    dobor_vals["sheet_id"] = self.sheet_id.id
                if self.coating_id:
                    dobor_vals["coating_id"] = self.coating_id.id
                self.line_id._pmk_update_from_picker(vals, dobor_vals=dobor_vals)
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
        def_len = int(self.plank_length or STANDARD_PLANK_LEN)
        for idx, r in enumerate(raw_rows or [], start=1):
            dev_raw = (r.get("dev_expr") or "").strip()
            if not dev_raw and r.get("cut_mm"):
                dev_raw = str(int(float(r.get("cut_mm"))))
            if not dev_raw:
                continue
            dev_mm, _bends, _nums = _parse_dev_expr(dev_raw)
            length = int(r.get("length") or 0) or def_len
            if dev_mm <= 0 or dev_mm > SHEET_W:
                errors.append(_("Строка %d: некорректная развёртка «%s» (до %d мм).") % (idx, dev_raw, int(SHEET_W)))
                continue
            if length <= 0 or length > MAX_LEN:
                errors.append(_("Строка %d: длина %d мм (до %d мм).") % (idx, length, int(MAX_LEN)))
                continue
            row_coat_id = int(r.get("coating_id") or 0)
            row_coat = self.env["pmk.dobor.coating"].browse(row_coat_id) if row_coat_id else self.coating_id
            valid.append({
                "name": _dobor_invoice_name(
                    r.get("title"), dev_mm, length, self.sheet_id, row_coat, dev_expr=dev_raw,
                ),
                "qty": max(1, int(r.get("qty") or 1)),
                "price_unit": float(r.get("price_unit") or 0.0),
            })
        if errors:
            raise UserError("\n".join(errors))
        if not valid:
            raise UserError(_("Введите хотя бы один доборный элемент (укажите развёртку)."))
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
        self._save_lines()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._save_lines()
        return {
            "type": "ir.actions.act_window",
            "name": _("Доборные элементы"),
            "res_model": "pmk.dobor.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "single",
                "default_sheet_id": self.sheet_id.id,
                "default_coating_id": self.coating_id.id,
                "default_plank_length": self.plank_length,
                "default_markup_coef": self.markup_coef,
                "default_bend_price": self.bend_price,
            },
        }


class SaleOrderDoborPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "dobor",
            "label": _("Доборный элемент"),
            "icon": "fa-bars",
            "method": "action_pmk_add_dobor_wizard",
        })
        return items

    def action_pmk_add_dobor_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Доборные элементы"),
            "res_model": "pmk.dobor.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }


class SaleOrderLineDoborPicker(models.Model):
    _inherit = "sale.order.line"

    def _pmk_try_expand_dobor_text(self, text):
        src = (text or "").strip()
        if not src or "(разв." in src:
            return None
        if not _DOBOR_MARKER_RE.search(src):
            return None
        vals, err = _parse_dobor_text(self.env, src)
        if err or not vals.get("dev_expr"):
            return None
        dev_mm, _bends, _nums = _parse_dev_expr(vals["dev_expr"])
        length = int(vals.get("plank_length") or STANDARD_PLANK_LEN)
        if dev_mm <= 0 or dev_mm > SHEET_W or length <= 0 or length > MAX_LEN:
            return None
        sheet = self.env["pmk.metal.sheet"].browse(vals["sheet_id"]) if vals.get("sheet_id") else False
        coating = self.env["pmk.dobor.coating"].browse(vals["coating_id"]) if vals.get("coating_id") else False
        return {
            "name": _dobor_invoice_name(
                vals.get("title"), dev_mm, length, sheet, coating, dev_expr=vals["dev_expr"],
            ),
            "qty": vals.get("qty"),
        }

    def _pmk_apply_dobor_expansion(self, info, drop_temp_tmpl=None):
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        self.name = info["name"]
        if dobor_tmpl:
            self.product_template_id = dobor_tmpl
            self.product_id = dobor_tmpl.product_variant_id
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if drop_temp_tmpl and drop_temp_tmpl.id and (not dobor_tmpl or drop_temp_tmpl.id != dobor_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            if custom_cat and drop_temp_tmpl.categ_id == custom_cat and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_dobor_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        if dobor_tmpl and tmpl.id == dobor_tmpl.id:
            return
        info = self._pmk_try_expand_dobor_text(tmpl.name)
        if info:
            self._pmk_apply_dobor_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_dobor_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        info = self._pmk_try_expand_dobor_text(self.name)
        if info:
            self._pmk_apply_dobor_expansion(info)

    @api.depends("product_id")
    def _compute_name(self):
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: dobor_tmpl
            and (l.product_id.product_tmpl_id == dobor_tmpl or l.product_template_id == dobor_tmpl)
            and l.name and "(разв." in l.name
        )
        super(SaleOrderLineDoborPicker, self - keep)._compute_name()

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        if not dobor_tmpl:
            return
        for line in self:
            if (line.product_template_id == dobor_tmpl
                    or line.product_id.product_tmpl_id == dobor_tmpl):
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        if dobor_tmpl and (self.product_template_id == dobor_tmpl
                           or self.product_id.product_tmpl_id == dobor_tmpl):
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_mode": "single",
                "default_qty": max(1, int(round(self.product_uom_qty or 1))),
                "default_price_unit": self.price_unit or 0.0,
            }
            if self.name:
                vals, err = _parse_dobor_text(self.env, self.name)
                if not err and vals:
                    for key in ("title", "dev_expr", "plank_length", "sheet_id", "coating_id"):
                        if vals.get(key):
                            ctx["default_" + key] = vals[key]
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры доборного элемента"),
                "res_model": "pmk.dobor.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()
