# -*- coding: utf-8 -*-
"""Быстрый подбор доборных элементов (ДЭ) прямо из счёта покупателю (2026-12-11).

Два режима в одном окне (переключатель сверху):
  • «Партия (таблица)» — общие Металл (толщина), Цвет/покрытие, Длина планки и Коэф. в шапке
    + быстрый OWL-грид (наименование, развёртка «250» или полки «20+150+30», длина, кол-во, цена);
  • «Один элемент (подробно)» — быстрый ввод («отлив 20+150+30 L2000 8017 10шт»),
    завальцовки, расчёт полос из листа 1250 (compute_dobor), себестоимость металла и история продаж.
"""
import json
import math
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


def _dobor_resolve_sheet(env, sheet, coating):
    """Подобрать оцинкованный или окрашенный лист той же толщины в зависимости от цвета."""
    if not sheet:
        return sheet
    Sheet = env["pmk.metal.sheet"]
    thick = sheet.thickness_mm or 0.0
    if not thick:
        return sheet
    want_painted = bool(coating and (coating.ral_code or "").strip())
    if want_painted:
        painted = Sheet.search(
            [("sheet_type", "ilike", "Окрашен"), ("thickness_mm", "=", thick)], limit=1
        )
        if painted:
            return painted
    else:
        zinc = Sheet.search(
            [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", thick)], limit=1
        )
        if zinc:
            return zinc
    return sheet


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
    avg_p = tmpl._pmk_avg_price(day) if hasattr(tmpl, "_pmk_avg_price") else 0.0
    if not avg_p:
        seller = tmpl._pmk_find_seller(day)
        avg_p = seller.price_discounted if seller else 0.0
    if not avg_p:
        return 0.0, mps
    if tmpl._pmk_is_sqm():
        return avg_p, mps
    per_unit = target._pmk_mass_per_unit(tmpl)
    if per_unit:
        return mps * (avg_p / per_unit), mps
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


_STD_CUTS = [104, 125, 138, 156, 178, 208, 250, 312, 416, 625, 1250]


def _round_to_std_cut(mm):
    v = float(mm or 0)
    if v <= 0:
        return 0
    for c in _STD_CUTS:
        if c >= v:
            return c
    return 1250


class PmkDoborBatch(models.Model):
    _name = "pmk.dobor.batch"
    _description = "Партия раскроя доборных элементов в счёте"
    _order = "id asc"

    name = fields.Char("Партия", required=True, default="Партия #1")
    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade", index=True)
    calc_method = fields.Selection(
        [
            ("std", "1. Стандартная развёртка"),
            ("stock_fact", "2. Факт. расход + обрезки"),
            ("coil_fact", "3. Бухта + обрезки"),
        ],
        string="Методика расчёта",
        default="stock_fact",
        required=True,
    )
    markup_coef = fields.Float("Коэф.", digits=(6, 2), default=1.3)
    bend_price = fields.Float("Цена за гиб, ₽", digits=(8, 2), default=70.0)
    default_length = fields.Integer("Длина по умолч., мм", default=STANDARD_PLANK_LEN)
    line_ids = fields.One2many("sale.order.line", "pmk_dobor_group_id", "Позиции партии")

    def _line_to_row_dict(self, line):
        row = {}
        if line.pmk_dobor_row_json:
            try:
                row = json.loads(line.pmk_dobor_row_json) or {}
            except Exception:
                row = {}
        if not row.get("dev_expr"):
            dline = getattr(line, "pmk_dobor_line_id", False)
            if dline:
                row.setdefault("title", dline.title or "Доборный элемент")
                row.setdefault("length", int(round(dline.plank_length or self.default_length or STANDARD_PLANK_LEN)))
                row.setdefault("sheet_id", dline.sheet_id.id if dline.sheet_id else 0)
                row.setdefault("coating_id", dline.coating_id.id if dline.coating_id else 0)
                if getattr(dline, "developed_width", 0):
                    row["dev_expr"] = str(int(round(dline.developed_width)))
            elif line.name:
                parsed, err = _parse_dobor_text(self.env, line.name)
                if not err and parsed:
                    for k in ("title", "dev_expr", "sheet_id", "coating_id"):
                        if parsed.get(k):
                            row.setdefault(k, parsed[k])
                    if parsed.get("plank_length"):
                        row.setdefault("length", parsed["plank_length"])
        row["sol_id"] = line.id
        row["uid"] = str(line.id)
        row["qty"] = max(1, int(round(line.product_uom_qty or 1)))
        row["length"] = int(row.get("length") or self.default_length or STANDARD_PLANK_LEN)
        row["bends"] = int(line.pmk_dobor_bends or row.get("bends") or 0)
        row["price_unit"] = float(line.price_unit or 0.0)
        if not row.get("profile_snapshot_json") and line.pmk_dobor_snapshot_json:
            row["profile_snapshot_json"] = line.pmk_dobor_snapshot_json
        return row

    def recalc_prices(self):
        Wizard = self.env["pmk.dobor.invoice.wizard"]
        for batch in self:
            lines = batch.line_ids.filtered(lambda l: not l.display_type)
            if not lines:
                continue
            rows = [batch._line_to_row_dict(l) for l in lines]
            req = [r for r in rows if (r.get("dev_expr") or "").strip()]
            if not req:
                continue
            res = Wizard.pmk_preview_cut(
                req, 0, 0, batch.default_length or STANDARD_PLANK_LEN, batch.order_id.id
            )
            if not res or not res.get("ok"):
                continue
            row_costs = res.get("row_costs") or {}
            cost_key = (
                "coil_metal_cost" if batch.calc_method == "coil_fact"
                else ("stock_metal_cost" if batch.calc_method == "stock_fact" else "std_metal_cost")
            )
            coef = float(batch.markup_coef or 0.0)
            bend_p = float(batch.bend_price or 0.0)
            for line, r in zip(lines, rows):
                if r.get("price_manual"):
                    continue
                rc = row_costs.get(str(line.id)) or row_costs.get(line.id) or {}
                metal_cost = float(rc.get(cost_key) or 0.0)
                bends = max(0, int(r.get("bends") or 0))
                has_metal = coef > 0 and metal_cost > 0
                has_bend = bend_p > 0 and bends > 0
                if has_metal or has_bend:
                    raw = (metal_cost * coef if has_metal else 0.0) + (bend_p * bends if has_bend else 0.0)
                    new_price = float(math.ceil(raw))
                    if abs((line.price_unit or 0.0) - new_price) > 0.001:
                        line.with_context(pmk_dobor_batch_sync=True).write({"price_unit": new_price})


    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("pmk_dobor_batch_sync") and any(
            k in vals for k in ("calc_method", "markup_coef", "bend_price", "default_length")
        ):
            self.recalc_prices()
        return res

    def action_recalc_prices(self):
        self.recalc_prices()
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    def action_open_in_wizard(self):
        self.ensure_one()
        batch_rows = [self._line_to_row_dict(l) for l in self.line_ids.filtered(lambda x: not x.display_type)]
        return {
            "type": "ir.actions.act_window",
            "name": _("Партия доборных элементов — %s") % self.name,
            "res_model": "pmk.dobor.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "batch",
                "default_batch_group_id": self.id,
                "default_calc_method": self.calc_method or "stock_fact",
                "default_markup_coef": self.markup_coef or 1.3,
                "default_bend_price": self.bend_price or 70.0,
                "default_plank_length": self.default_length or STANDARD_PLANK_LEN,
                "default_batch_json": json.dumps(batch_rows, ensure_ascii=False),
            },
        }


class DoborInvoiceWizard(models.TransientModel):
    _name = "pmk.dobor.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("markup_coef", "bend_price")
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
    batch_group_id = fields.Many2one("pmk.dobor.batch", "Редактируемая партия")
    calc_method = fields.Selection(
        [
            ("std", "1. Стандартная развёртка"),
            ("stock_fact", "2. Факт. расход + обрезки"),
            ("coil_fact", "3. Бухта + обрезки"),
        ],
        string="Методика расчёта",
        default="std",
    )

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
    total_length_m = fields.Float("Общая длина, м", digits=(12, 2))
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

    @api.onchange("qty", "plank_length")
    def _onchange_qty_total_length_m(self):
        if (self.plank_length or 0) > 0 and (self.qty or 0) > 0:
            self.total_length_m = round(self.qty * self.plank_length / 1000.0, 2)
        else:
            self.total_length_m = 0.0

    @api.onchange("total_length_m")
    def _onchange_total_length_m(self):
        if (self.plank_length or 0) > 0 and (self.total_length_m or 0) > 0:
            self.qty = max(1, math.ceil(self.total_length_m / (self.plank_length / 1000.0)))

    @api.onchange("coating_id")
    def _onchange_coating_resolve_sheet(self):
        if self.sheet_id:
            self.sheet_id = _dobor_resolve_sheet(self.env, self.sheet_id, self.coating_id)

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
    def pmk_dobor_sheets(self):
        """Уникальные толщины листа для доборок (оцинковка/окрашенный выбираются по цвету)."""
        sheets = self.env["pmk.metal.sheet"].search(
            [("sheet_type", "in", ("Оцинкованный", "Окрашенный"))],
            order="thickness_mm asc, id asc",
        )
        by_thick = {}
        for s in sheets:
            t = round(float(s.thickness_mm or 0.0), 2)
            if t <= 0:
                continue
            if t not in by_thick or s.sheet_type == "Оцинкованный":
                by_thick[t] = s
        out = []
        for t in sorted(by_thick):
            s = by_thick[t]
            lbl = ("%g мм" % t).replace(".", ",")
            out.append({"id": s.id, "name": lbl, "thickness_mm": t})
        return out

    @api.model
    def pmk_dobor_coatings(self):
        """Список покрытий (Цинк / RAL) для выпадающего выбора в каждой строке партии."""
        return [
            {
                "id": c.id,
                "name": c.name,
                "ral_code": c.ral_code or "",
                "color_hex": getattr(c, "color_hex", "") or getattr(c, "hex", "") or "",
            }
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

        def _get_price(row_sheet_id, row_coat_id):
            sid = int(row_sheet_id or 0) or (sheet.id if sheet else 0)
            cid = int(row_coat_id or 0) or (default_coating.id if default_coating else 0)
            key = (sid, cid)
            if key not in price_cache:
                sh = self.env["pmk.metal.sheet"].browse(sid) if sid else self.env["pmk.metal.sheet"]
                coat = self.env["pmk.dobor.coating"].browse(cid) if cid else self.env["pmk.dobor.coating"]
                price_cache[key] = _dobor_sheet_price_sqm(self.env, sh, coat, day)
            return price_cache[key]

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
            price_sqm, mps = _get_price(r.get("sheet_id"), r.get("coating_id"))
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
        DoborTmpl = self.env["pmk.dobor.template"].sudo() if "pmk.dobor.template" in self.env else False
        tmpl_by_id = {}
        tmpl_by_name = {}
        if DoborTmpl:
            for dt in DoborTmpl.search([("active", "=", True)]):
                if dt.product_tmpl_id and dt.product_tmpl_id.product_variant_id:
                    tmpl_by_id[dt.id] = dt.product_tmpl_id.product_variant_id
                    tmpl_by_name[(dt.name or "").strip().lower()] = dt.product_tmpl_id.product_variant_id

        def _resolve_dobor_product(title_str, template_id=0):
            if template_id and int(template_id) in tmpl_by_id:
                return tmpl_by_id[int(template_id)]
            key = (title_str or "").strip().lower()
            if key and key in tmpl_by_name:
                return tmpl_by_name[key]
            return product

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите развёртку и длину планки."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            single_prod = _resolve_dobor_product(self.title)
            vals = {
                "product_id": single_prod.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
                "pmk_dobor_bends": int(self.bends_count or 0),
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
                _dev_mm, _bends, _nums = _parse_dev_expr(self.dev_expr)
                dobor_vals["bends"] = int(self.bends_count or _bends or 0)
                if _nums:
                    segs = [{"len": float(v), "dir": (idx % 2) * 90} for idx, v in enumerate(_nums)]
                    dobor_vals["profile_snapshot_json"] = json.dumps({
                        "start": {"x": 180, "y": 300},
                        "segs": segs,
                    })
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
            row_sheet_id = int(r.get("sheet_id") or 0)
            row_sheet = self.env["pmk.metal.sheet"].browse(row_sheet_id) if row_sheet_id else self.sheet_id
            row_coat_id = int(r.get("coating_id") or 0)
            row_coat = self.env["pmk.dobor.coating"].browse(row_coat_id) if row_coat_id else self.coating_id
            row_prod = _resolve_dobor_product(r.get("title"), r.get("template_id") or 0)
            valid.append({
                "product_id": row_prod.id,
                "name": _dobor_invoice_name(
                    r.get("title"), dev_mm, length, row_sheet, row_coat, dev_expr=dev_raw,
                ),
                "qty": max(1, int(r.get("qty") or 1)),
                "price_unit": float(r.get("price_unit") or 0.0),
                "bends": max(0, int(float(r.get("bends") if r.get("bends") not in (None, "") else _bends))),
                "profile_snapshot_json": (r.get("profile_snapshot_json") or "").strip() or False,
                "sol_id": int(r.get("sol_id") or 0),
                "row_json": json.dumps({
                    "title": (r.get("title") or "").strip(),
                    "dev_expr": dev_raw,
                    "cut_mm": float(r.get("cut_mm") or 0),
                    "cut_mode": str(r.get("cut_mode") or ""),
                    "bends": max(0, int(float(r.get("bends") if r.get("bends") not in (None, "") else _bends))),
                    "length": length,
                    "sheet_id": row_sheet.id if row_sheet else 0,
                    "coating_id": row_coat.id if row_coat else 0,
                    "template_id": int(r.get("template_id") or 0),
                    "profile_snapshot_json": (r.get("profile_snapshot_json") or "").strip() or "",
                    "price_manual": bool(r.get("price_manual")),
                }, ensure_ascii=False),
            })
        if errors:
            raise UserError("\n".join(errors))
        if not valid:
            raise UserError(_("Введите хотя бы один доборный элемент (укажите развёртку)."))

        method = self.calc_method or "std"
        coef = float(self.markup_coef or 0.0)
        bend_p = float(self.bend_price or 0.0)
        if self.batch_group_id:
            group = self.batch_group_id
            group.write({
                "calc_method": method,
                "markup_coef": coef,
                "bend_price": bend_p,
                "default_length": def_len,
            })
            existing_by_id = {l.id: l for l in group.line_ids}
            kept_ids = set()
            sync_order = self.order_id.with_context(pmk_dobor_batch_sync=True)
            cmds = []
            for row in valid:
                lvals = {
                    "product_id": row["product_id"],
                    "name": row["name"],
                    "product_uom_qty": row["qty"],
                    "price_unit": row["price_unit"],
                    "pmk_dobor_bends": row["bends"],
                    "pmk_dobor_snapshot_json": row["profile_snapshot_json"],
                    "pmk_dobor_row_json": row["row_json"],
                    "pmk_dobor_group_id": group.id,
                }
                sid = row["sol_id"]
                if sid and sid in existing_by_id:
                    kept_ids.add(sid)
                    cmds.append(Command.update(sid, lvals))
                else:
                    cmds.append(Command.create(lvals))
            for sid in existing_by_id:
                if sid not in kept_ids:
                    cmds.append(Command.unlink(sid))
            if cmds:
                sync_order.write({"order_line": cmds})
            group.recalc_prices()
        else:
            existing_cnt = self.env["pmk.dobor.batch"].search_count([("order_id", "=", self.order_id.id)])
            group = self.env["pmk.dobor.batch"].create({
                "name": _("Партия #%d") % (existing_cnt + 1),
                "order_id": self.order_id.id,
                "calc_method": method,
                "markup_coef": coef,
                "bend_price": bend_p,
                "default_length": def_len,
            })
            cmds = [
                Command.create({
                    "product_id": row["product_id"],
                    "name": row["name"],
                    "product_uom_qty": row["qty"],
                    "price_unit": row["price_unit"],
                    "pmk_dobor_bends": row["bends"],
                    "pmk_dobor_snapshot_json": row["profile_snapshot_json"],
                    "pmk_dobor_row_json": row["row_json"],
                    "pmk_dobor_group_id": group.id,
                })
                for row in valid
            ]
            if cmds:
                self.order_id.with_context(pmk_dobor_batch_sync=True).write({"order_line": cmds})
                group.recalc_prices()

    @api.model
    def pmk_preview_cut(self, rows, sheet_id, coating_id, default_length=2500, order_id=False):
        """Предварительный раскрой партии доборки + расчёт себестоимости металла
        по 3 методикам:
          1) std        — округление до стандартной развёртки;
          2) stock_fact — фактический раскрой стандартного листа 1250×2500 с распределением обрезков;
          3) coil_fact  — фактический раскрой с бухты 1250 с распределением обрезков.
        Если в партии разные цвета (coating_id), раскрой и обрезки считаются отдельно по каждому цвету.
        """
        from odoo.addons.pmk_calc.tools import dobor_cut

        sheet = self.env["pmk.metal.sheet"].browse(sheet_id) if sheet_id else self.env["pmk.metal.sheet"]
        def_coating = self.env["pmk.dobor.coating"].browse(coating_id) if coating_id else self.env["pmk.dobor.coating"]
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        def_len = int(default_length or 2500)

        # Группируем строки по металлу и цвету (sheet_id, coating_id), чтобы разные металлы/цвета не мешались
        by_group = {}
        for idx, r in enumerate(rows or [], 1):
            dev_raw = (r.get("dev_expr") or "").strip()
            dev_mm, _bends, _fl = _parse_dev_expr(dev_raw)
            if dev_mm <= 0:
                continue
            length_mm = int(r.get("length") or def_len or 2500)
            qty = max(1, int(r.get("qty") or 1))
            sid = int(r.get("sheet_id") or 0) or (sheet.id if sheet else 0)
            cid = int(r.get("coating_id") or 0) or (def_coating.id if def_coating else 0)
            net_area_one = (dev_mm / 1000.0) * (length_mm / 1000.0)
            by_group.setdefault((sid, cid), []).append({
                "uid": r.get("uid") or idx,
                "idx": idx,
                "dev": float(dev_mm),
                "length": float(length_mm),
                "qty": qty,
                "net_area_one": net_area_one,
                "net_area_total": net_area_one * qty,
            })

        if not by_group:
            return {"ok": False, "error": "Введите хотя бы одну позицию с развёрткой."}

        tot_std = {"sheets": 0, "lengths": [], "length_m": 0.0, "m2": 0.0, "kg": 0.0, "cost_rub": 0, "svgs": [], "net_m2": 0.0}
        tot_coil = {"sheets": 0, "lengths": [], "length_m": 0.0, "m2": 0.0, "kg": 0.0, "cost_rub": 0, "svgs": [], "net_m2": 0.0}
        row_costs = {}  # uid -> {stock_metal_cost, coil_metal_cost, stock_k, coil_k}

        for (sid, cid), items in by_group.items():
            row_sheet = self.env["pmk.metal.sheet"].browse(sid) if sid else sheet
            coat = self.env["pmk.dobor.coating"].browse(cid) if cid else def_coating
            price_sqm, mps = _dobor_sheet_price_sqm(self.env, row_sheet, coat, day)
            if not mps:
                mps = (row_sheet.thickness_mm if row_sheet and row_sheet.thickness_mm else 0.5) * 7.85

            strips = [(it["dev"], it["length"], "№%d" % it["idx"], it["qty"]) for it in items]
            try:
                res = dobor_cut.plan(strips, mps)
            except Exception as e:
                return {"ok": False, "error": str(e)}
            if not res or not res.get("stock"):
                return {"ok": False, "error": "Не удалось построить раскрой."}

            net_sum = sum(it["net_area_total"] for it in items)
            st = res["stock"]
            cl = res["coil"]
            st_m2 = float(st.get("m2") or 0.0)
            cl_m2 = float(cl.get("m2") or 0.0)
            k_st = (st_m2 / net_sum) if net_sum > 0 else 1.0
            k_cl = (cl_m2 / net_sum) if net_sum > 0 else 1.0

            for it in items:
                std_area = (_round_to_std_cut(it["dev"]) / 1000.0) * (it["length"] / 1000.0)
                row_costs[it["uid"]] = {
                    "std_metal_cost": round(std_area * price_sqm, 2) if price_sqm > 0 else 0.0,
                    "stock_metal_cost": round(it["net_area_one"] * k_st * price_sqm, 2) if price_sqm > 0 else 0.0,
                    "coil_metal_cost": round(it["net_area_one"] * k_cl * price_sqm, 2) if price_sqm > 0 else 0.0,
                    "stock_k": round(k_st, 3),
                    "coil_k": round(k_cl, 3),
                }

            for acc, v in ((tot_std, st), (tot_coil, cl)):
                vm2 = float(v.get("m2") or 0.0)
                acc["sheets"] += int(v.get("sheets") or 0)
                acc["length_m"] += float(v.get("length_m") or 0.0)
                acc["m2"] += vm2
                acc["kg"] += float(v.get("kg") or 0.0)
                acc["net_m2"] += net_sum
                acc["cost_rub"] += int(round(vm2 * price_sqm)) if price_sqm > 0 else 0
                if v.get("lengths"):
                    acc["lengths"].append(v["lengths"])
                for card in (v.get("maps") or [])[:10]:
                    if len(acc["svgs"]) < 12:
                        title = dobor_cut.card_title(card)
                        svg = dobor_cut.sheet_svg(card, title=title, width=420.0)
                        acc["svgs"].append({"title": title, "count": card.get("count", 1), "svg": svg})

        def _finalize(acc):
            use_pct = round(100.0 * acc["net_m2"] / acc["m2"], 1) if acc["m2"] > 0 else 0.0
            waste_pct = round(100.0 * (acc["m2"] - acc["net_m2"]) / acc["net_m2"], 1) if acc["net_m2"] > 0 else 0.0
            return {
                "sheets": acc["sheets"],
                "lengths_text": " + ".join(acc["lengths"]),
                "total_len_m": round(acc["length_m"], 2),
                "mass_kg": round(acc["kg"], 1),
                "use_pct": use_pct,
                "waste_pct": max(0.0, waste_pct),
                "area_m2": round(acc["m2"], 2),
                "cost_rub": acc["cost_rub"],
                "svgs": acc["svgs"],
            }

        std_v = _finalize(tot_std)
        coil_v = _finalize(tot_coil)
        save_kg = max(0.0, round(std_v["mass_kg"] - coil_v["mass_kg"], 1))
        save_pct = max(0.0, round(100.0 * save_kg / std_v["mass_kg"], 1)) if std_v["mass_kg"] > 0 else 0.0
        save_rub = max(0, std_v["cost_rub"] - coil_v["cost_rub"])
        return {
            "ok": True,
            "std": std_v,
            "coil": coil_v,
            "save_kg": save_kg,
            "save_pct": save_pct,
            "save_rub": save_rub,
            "row_costs": row_costs,
        }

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
        if getattr(self, "pmk_dobor_group_id", False):
            group = self.pmk_dobor_group_id
            batch_rows = [group._line_to_row_dict(l) for l in group.line_ids.filtered(lambda x: not x.display_type)]
            return {
                "type": "ir.actions.act_window",
                "name": _("Партия доборных элементов — %s") % group.name,
                "res_model": "pmk.dobor.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": {
                    "default_order_id": self.order_id.id,
                    "default_mode": "batch",
                    "default_batch_group_id": group.id,
                    "default_calc_method": group.calc_method or "stock_fact",
                    "default_markup_coef": group.markup_coef or 1.3,
                    "default_bend_price": group.bend_price or 70.0,
                    "default_plank_length": group.default_length or STANDARD_PLANK_LEN,
                    "default_batch_json": json.dumps(batch_rows, ensure_ascii=False),
                },
            }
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
            dline = getattr(self, "pmk_dobor_line_id", False)
            if dline:
                if dline.title:
                    ctx["default_title"] = dline.title
                if dline.plank_length:
                    ctx["default_plank_length"] = int(round(dline.plank_length))
                if dline.sheet_id:
                    ctx["default_sheet_id"] = dline.sheet_id.id
                if dline.coating_id:
                    ctx["default_coating_id"] = dline.coating_id.id
                dev_expr = ""
                snap_raw = getattr(dline, "profile_snapshot_json", "") or ""
                if snap_raw:
                    try:
                        snap = json.loads(snap_raw)
                        segs = snap.get("segs") or []
                        lens = [("%g" % float(s.get("len") or 0)).replace(".", ",") for s in segs if float(s.get("len") or 0) > 0]
                        if lens:
                            dev_expr = "+".join(lens)
                    except Exception:
                        dev_expr = ""
                if not dev_expr and getattr(dline, "developed_width", 0):
                    dev_expr = ("%g" % float(dline.developed_width)).replace(".", ",")
                if dev_expr:
                    ctx["default_dev_expr"] = dev_expr
                _dev_mm, bends_from_expr, _nums = _parse_dev_expr(dev_expr)
                hems_cnt = int(getattr(dline, "hems", 0) or 0)
                if not hems_cnt:
                    hems_cnt = int(bool(getattr(dline, "hem_start", False))) + int(bool(getattr(dline, "hem_end", False)))
                if hems_cnt:
                    ctx["default_hems"] = str(min(2, hems_cnt))
                bends_val = int(getattr(self, "pmk_dobor_bends", 0) or getattr(dline, "bends", 0) or 0) or (bends_from_expr + hems_cnt)
                if bends_val:
                    ctx["default_bends_count"] = bends_val
            elif self.name:
                vals, err = _parse_dobor_text(self.env, self.name)
                if not err and vals:
                    for key in ("title", "dev_expr", "plank_length", "sheet_id", "coating_id"):
                        if vals.get(key):
                            ctx["default_" + key] = vals[key]
                    bends_from_expr = 0
                    if vals.get("dev_expr"):
                        _dev_mm, bends_from_expr, _nums = _parse_dev_expr(vals["dev_expr"])
                    b_val = int(getattr(self, "pmk_dobor_bends", 0) or bends_from_expr)
                    if b_val:
                        ctx["default_bends_count"] = b_val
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


class SaleOrderDoborBatch(models.Model):
    _inherit = "sale.order"

    @api.model
    def action_pmk_group_dobor_lines(self, order_id, line_ids):
        order = self.browse(int(order_id)).exists()
        if not order:
            raise UserError(_("Счёт не найден."))
        lines = self.env["sale.order.line"].browse([int(x) for x in (line_ids or [])]).exists().filtered(
            lambda l: l.order_id.id == order.id and not l.display_type and l.pmk_prod_type == "dobor"
        )
        if len(lines) < 2:
            raise UserError(_("Выберите минимум 2 позиции доборных элементов для объединения в партию."))
        existing_cnt = self.env["pmk.dobor.batch"].search_count([("order_id", "=", order.id)])
        group = self.env["pmk.dobor.batch"].create({
            "name": _("Партия #%d") % (existing_cnt + 1),
            "order_id": order.id,
            "calc_method": "stock_fact",
            "markup_coef": 1.3,
            "bend_price": 70.0,
            "default_length": STANDARD_PLANK_LEN,
        })
        for l in lines:
            row = group._line_to_row_dict(l)
            l.with_context(pmk_dobor_batch_sync=True).write({
                "pmk_dobor_group_id": group.id,
                "pmk_dobor_row_json": json.dumps(row, ensure_ascii=False),
            })
        group.recalc_prices()
        return {"ok": True, "group_id": group.id, "group_name": group.name, "count": len(lines)}
