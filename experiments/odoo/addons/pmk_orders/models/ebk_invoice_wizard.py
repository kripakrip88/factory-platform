# -*- coding: utf-8 -*-
"""Калькулятор подбора элементов безопасности кровли (ЭБК) в счёт (2026-12-11).

Реализовано по паспортам СТО 0141748915-001-2024 (исполнение профильная труба 20×20×1,5 / 20×20×2):
  • ВОСТОК-600 (600×3000, 2 трубы 20×20×1,5)
  • ВОСТОК-600 СнГ (600×3000, 4 трубы 20×20×1,5)
  • ВОСТОК-1200 СнГ (1200×3000, 6 труб 20×20×2)
  • СНЕЖОК-3000 (L=3000, 2 трубы 20×20×1,5)
  • ПМ-1250 (переходной мостик 400×1250)
  • ПМ-1200 с ограждением (400×1200)
  • КЛ-1860 (кровельная лестница КЛ-1 455×1860)

Поддерживает:
  • Тип кровли «Профлист / МЧ» и «Фальцевая кровля» (на все позиции, включая ПМ и КЛ);
  • Галочку «Крепёж к кровле (глухари 8×60)» — включена по умолчанию (для профлиста/МЧ);
  • Два режима расчёта: «По прайсу (норматив)» и «От металла и метизов» (живые цены
    из справочника металла + покраска + метизы × коэффициент);
  • Ввод либо количества комплектов, либо длины ската/карниза в метрах (автоокругление вверх);
  • Сводный расчёт потребности в хлыстах труб 6 м, листах 1,5 мм и всех метизах.
"""
import math
from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

ROOF_TYPES = [
    ("prof", "Профлист / МЧ"),
    ("falts", "Фальцевая кровля"),
]

CALC_MODES = [
    ("price", "По прайсу (норматив)"),
    ("metal", "От металла и метизов"),
]

# Справочные спецификации 7 стандартных изделий (исполнение 20×20×1,5 / 20×20×2)
EBK_CATALOG = [
    {
        "code": "vostok_600",
        "title": "Ограждение кровельное «ВОСТОК-600» 600×3000 мм",
        "short": "ВОСТОК-600 (600×3000)",
        "tube_note": "труба 20×20×1,5",
        "step_m": 3.0,
        "supports": 3,
        "weight_kg": 9.5,
        "price_field": "price_vostok_600",
        "sheet_field": "sheet_sqm_vostok_600",
        "pipes": {"20x20_15": 6.0, "15x15_15": 0.16},
        "bolt_m6x16": 9,
        "bolt_m8x40": 0,
        "screw_48x16": 4,
        "screw_42x16": 6,
        "epdm_4": 6,
        "epdm_10": 0,
        "glukhar": 6,
    },
    {
        "code": "vostok_600_sng",
        "title": "Ограждение кровельное со снегозадержателем «ВОСТОК-600 СнГ» 600×3000 мм",
        "short": "ВОСТОК-600 СнГ (600×3000)",
        "tube_note": "труба 20×20×1,5",
        "step_m": 3.0,
        "supports": 3,
        "weight_kg": 14.5,
        "price_field": "price_vostok_600_sng",
        "sheet_field": "sheet_sqm_vostok_600",
        "pipes": {"20x20_15": 12.0, "15x15_15": 0.32},
        "bolt_m6x16": 9,
        "bolt_m8x40": 0,
        "screw_48x16": 8,
        "screw_42x16": 12,
        "epdm_4": 6,
        "epdm_10": 0,
        "glukhar": 6,
    },
    {
        "code": "vostok_1200_sng",
        "title": "Ограждение кровельное со снегозадержателем «ВОСТОК-1200 СнГ» 1200×3000 мм",
        "short": "ВОСТОК-1200 СнГ (1200×3000)",
        "tube_note": "труба 20×20×2",
        "step_m": 3.0,
        "supports": 3,
        "weight_kg": 25.8,
        "price_field": "price_vostok_1200_sng",
        "sheet_field": "sheet_sqm_vostok_1200",
        "pipes": {"20x20_2": 18.0, "15x15_15": 0.48},
        "bolt_m6x16": 9,
        "bolt_m8x40": 0,
        "screw_48x16": 12,
        "screw_42x16": 18,
        "epdm_4": 6,
        "epdm_10": 0,
        "glukhar": 6,
    },
    {
        "code": "snezhok",
        "title": "Снегозадержатель трубчатый «СНЕЖОК-3000» L=3000 мм",
        "short": "СНЕЖОК-3000 (L=3000)",
        "tube_note": "труба 20×20×1,5",
        "step_m": 3.0,
        "supports": 3,
        "weight_kg": 8.0,
        "price_field": "price_snezhok",
        "sheet_field": "sheet_sqm_snezhok",
        "pipes": {"20x20_15": 6.0, "15x15_15": 0.16},
        "bolt_m6x16": 0,
        "bolt_m8x40": 0,
        "screw_48x16": 8,
        "screw_42x16": 0,
        "epdm_4": 6,
        "epdm_10": 0,
        "glukhar": 6,
    },
    {
        "code": "pm_1250",
        "title": "Переходной мостик кровельный «ПМ-1250» 400×1250 мм",
        "short": "ПМ-1250 (400×1250)",
        "tube_note": "",
        "step_m": 1.25,
        "supports": 2,
        "weight_kg": 9.5,
        "price_field": "price_pm_1250",
        "sheet_field": "sheet_sqm_pm_1250",
        "pipes": {},
        "bolt_m6x16": 16,
        "bolt_m8x40": 0,
        "screw_48x16": 0,
        "screw_42x16": 0,
        "epdm_4": 0,
        "epdm_10": 4,
        "glukhar": 4,
    },
    {
        "code": "pm_1200_og",
        "title": "Переходной мостик с ограждением «ПМ-1200» 400×1200 мм",
        "short": "ПМ-1200 с ограждением",
        "tube_note": "труба 20×20×1,5",
        "step_m": 1.20,
        "supports": 2,
        "weight_kg": 15.0,
        "price_field": "price_pm_1200_og",
        "sheet_field": "sheet_sqm_pm_1200_og",
        "pipes": {"20x20_15": 2.4, "15x15_15": 0.08},
        "bolt_m6x16": 24,
        "bolt_m8x40": 0,
        "screw_48x16": 2,
        "screw_42x16": 4,
        "epdm_4": 0,
        "epdm_10": 4,
        "glukhar": 4,
    },
    {
        "code": "kl_1860",
        "title": "Кровельная лестница «КЛ-1860» (КЛ-1 455×1860 мм)",
        "short": "КЛ-1860 (455×1860)",
        "tube_note": "",
        "step_m": 1.86,
        "supports": 4,
        "weight_kg": 10.75,
        "price_field": "price_kl_1860",
        "sheet_field": "sheet_sqm_kl_1860",
        "pipes": {"40x20_2": 3.72, "vgp_20": 2.49},
        "bolt_m6x16": 0,
        "bolt_m8x40": 4,
        "screw_48x16": 0,
        "screw_42x16": 0,
        "epdm_4": 0,
        "epdm_10": 8,
        "glukhar": 8,
    },
]

EBK_BY_CODE = {item["code"]: item for item in EBK_CATALOG}

# Стандартные теоретические массы 1 п.м. труб (кг/м), если профиль не привязан
PIPE_FALLBACK_MASS = {
    "20x20_15": 0.84,
    "20x20_2": 1.08,
    "15x15_15": 0.61,
    "40x20_2": 1.70,
    "vgp_20": 1.66,
}

PIPE_LABELS = {
    "20x20_15": "Труба 20×20×1,5",
    "20x20_2": "Труба 20×20×2",
    "15x15_15": "Труба 15×15×1,5 (вставки)",
    "40x20_2": "Труба 40×20×2 (тетива КЛ)",
    "vgp_20": "Труба ВГП 20×2,5 (ступени КЛ)",
}


def _ceil_rub(val):
    return float(math.ceil(val)) if val and val > 0 else 0.0


def _fmt_int(val):
    return "{:,.0f}".format(round(val or 0)).replace(",", " ")


def _fmt_float(val, digits=1):
    return ("{:,.%df}" % digits).format(val or 0.0).replace(",", " ").replace(".", ",")


def _sheet_price_per_sqm(sheet, fallback_kg, day):
    """Цена листа 1,5 мм за 1 м² (₽) из прайса поставщиков или резерва."""
    mps = (sheet.mass_per_sqm if sheet and sheet.mass_per_sqm else 11.775)
    if sheet and sheet.product_tmpl_id:
        tmpl = sheet.product_tmpl_id
        seller = tmpl._pmk_find_seller(day)
        if seller and seller.price_discounted:
            if tmpl._pmk_is_sqm():
                return seller.price_discounted, mps
            per_unit = sheet._pmk_mass_per_unit(tmpl)
            if per_unit:
                return mps * (seller.price_discounted / per_unit), mps
    return mps * (fallback_kg or 95.0), mps


def _profile_price_per_m(profile, key, fallback_kg, day):
    """Цена 1 п.м. трубы (₽) и масса 1 п.м. (кг/м)."""
    mpm = (profile.mass_per_meter if profile and profile.mass_per_meter else PIPE_FALLBACK_MASS[key])
    if profile and profile.product_tmpl_id:
        tmpl = profile.product_tmpl_id
        seller = tmpl._pmk_find_seller(day)
        if seller and seller.price_discounted:
            per_unit = profile._pmk_mass_per_unit(tmpl) if hasattr(profile, "_pmk_mass_per_unit") else 0.0
            if per_unit:
                return mpm * (seller.price_discounted / per_unit), mpm
            # Если цена задана за метр или тонну
            uom_name = (tmpl.uom_id.name or "").lower()
            if "т" in uom_name and "шт" not in uom_name:
                return mpm * (seller.price_discounted / 1000.0), mpm
            if "кг" in uom_name:
                return mpm * seller.price_discounted, mpm
            if "м" in uom_name:
                return seller.price_discounted, mpm
    return mpm * (fallback_kg or 95.0), mpm


class EbkInvoiceWizard(models.TransientModel):
    _name = "pmk.ebk.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("coef",)
    _description = "Подбор элементов безопасности кровли (ЭБК) в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")
    settings_id = fields.Many2one(
        "pmk.ebk.settings", "Нормативы ЭБК",
        default=lambda self: self._default_settings(),
        help="Датированный справочник прайса, металла, метизов и покраски ЭБК.",
    )

    calc_mode = fields.Selection(
        CALC_MODES, "Расчёт цены", required=True, default="price",
        help="«По прайсу» — фиксированные цены комплектов из норматива; "
             "«От металла и метизов» — себестоимость листа 1,5 мм + трубы + покраска + метизы × коэффициент.",
    )
    roof_type = fields.Selection(
        ROOF_TYPES, "Тип кровли", required=True, default="prof",
        help="При фальцевой кровле на все позиции (ограждения, СнГ, мостики, лестницы) вместо EPDM и глухарей "
             "комплектуются прижимные скобы для фальца + болты М6×40.",
    )
    include_glukhar = fields.Boolean(
        "Крепёж к кровле (глухари 8×60)", default=True,
        help="Включить шурупы-глухари 8×60 в комплект поставки (для профлиста / металлочерепицы).",
    )
    coating_id = fields.Many2one(
        "pmk.dobor.coating", "Цвет покрытия", required=True,
        default=lambda self: self._default_coating(),
    )
    show_all_colors = fields.Boolean(
        "Все цвета", default=False,
        help="Выкл. — только избранные цвета справочника; Вкл. — расширенный список всех цветов RAL.",
    )
    coef = fields.Float(
        "Коэф. наценки", digits=(6, 2), default=1.80,
        help="Множитель на себестоимость в режиме «От металла и метизов».",
    )

    line_ids = fields.One2many("pmk.ebk.invoice.wizard.line", "wizard_id", string="Позиции ЭБК")
    total_qty = fields.Integer("Комплектов", compute="_compute_summary")
    total_weight = fields.Float("Общий вес, кг", digits=(10, 1), compute="_compute_summary")
    amount_total = fields.Float("Итого, ₽", digits=(12, 2), compute="_compute_summary")
    summary_html = fields.Html("Сводка по материалам и метизам", compute="_compute_summary", sanitize=False)

    def _order_day(self):
        order_id = self.env.context.get("default_order_id")
        order = self.order_id or (self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"])
        return (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )

    def _default_settings(self):
        return self.env["pmk.ebk.settings"]._get_current(self._order_day()).id

    def _default_coating(self):
        Coating = self.env["pmk.dobor.coating"]
        rec = Coating.search([("ral_code", "=", "8017")], limit=1)
        if not rec:
            rec = Coating.search([("is_favorite", "=", True)], limit=1) or Coating.search([], limit=1)
        return rec.id

    def _get_material_rates(self):
        """Словарь цен материалов (лист м² и трубы п.м.) на дату счёта."""
        s = self.settings_id or self.env["pmk.ebk.settings"]._get_current(self._order_day())
        day = self._order_day()
        fb = s.fallback_metal_price_kg or 95.0
        sheet_sqm, sheet_mps = _sheet_price_per_sqm(s.sheet_15_id, fb, day)
        pipes = {
            "20x20_15": _profile_price_per_m(s.pipe_20x20_15_id, "20x20_15", fb, day),
            "20x20_2": _profile_price_per_m(s.pipe_20x20_2_id, "20x20_2", fb, day),
            "15x15_15": _profile_price_per_m(s.pipe_15x15_15_id, "15x15_15", fb, day),
            "40x20_2": _profile_price_per_m(s.pipe_40x20_2_id, "40x20_2", fb, day),
            "vgp_20": _profile_price_per_m(s.pipe_vgp_20_id, "vgp_20", fb, day),
        }
        return s, sheet_sqm, sheet_mps, pipes

    def _calc_item_economics(self, code, rates=None):
        """Вернуть (cost_unit, price_unit) для 1 комплекта позиции code."""
        item = EBK_BY_CODE[code]
        s, sheet_sqm_price, _mps, pipes = rates or self._get_material_rates()
        is_falts = self.roof_type == "falts"
        with_glukhar = (not is_falts) and bool(self.include_glukhar)
        clamps_per_sup = max(int(s.falts_clamps_per_support or 4), 1)

        # 1. Себестоимость (металл + покраска + метизы)
        sheet_area = getattr(s, item["sheet_field"], 0.0) or 0.0
        metal_cost = sheet_area * sheet_sqm_price
        for pkey, pm in item["pipes"].items():
            p_price, _mpm = pipes[pkey]
            metal_cost += pm * p_price

        paint_cost = item["weight_kg"] * (s.paint_price_kg or 0.0)

        hw_cost = (
            item["bolt_m6x16"] * (s.cost_bolt_m6x16_set or 0.0)
            + item["bolt_m8x40"] * (s.cost_bolt_m8x40_set or 0.0)
            + item["screw_48x16"] * (s.cost_screw_48x16 or 0.0)
            + item["screw_42x16"] * (s.cost_screw_42x16 or 0.0)
        )
        if is_falts:
            hw_cost += (item["supports"] * clamps_per_sup) * (s.cost_falts_clamp_set or 0.0)
        else:
            hw_cost += (
                item["epdm_4"] * (s.cost_epdm_4 or 0.0)
                + item["epdm_10"] * (s.cost_epdm_10 or 0.0)
            )
            if with_glukhar:
                hw_cost += item["glukhar"] * (s.cost_glukhar_8x60 or 0.0)

        cost_unit = round(metal_cost + paint_cost + hw_cost, 2)

        # 2. Цена клиенту по выбранному режиму
        if self.calc_mode == "price":
            base_price = getattr(s, item["price_field"], 0.0) or 0.0
            if base_price > 0:
                price_unit = base_price
                if is_falts:
                    price_unit += item["supports"] * (s.price_falts_per_support or 0.0)
                elif with_glukhar:
                    price_unit += item["glukhar"] * (s.price_glukhar_unit or 0.0)
                price_unit = _ceil_rub(price_unit)
            else:
                price_unit = 0.0
        else:
            coef = self.coef if self.coef and self.coef > 0 else (s.metal_coef or 1.0)
            price_unit = _ceil_rub(cost_unit * coef)

        return cost_unit, price_unit

    def _recalc_lines(self):
        rates = self._get_material_rates()
        for line in self.line_ids:
            if line.item_code not in EBK_BY_CODE:
                continue
            cost_u, price_u = self._calc_item_economics(line.item_code, rates=rates)
            line.cost_unit = cost_u
            line.price_unit = price_u

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        s = self.env["pmk.ebk.settings"].browse(vals.get("settings_id")) if vals.get("settings_id") else self.env["pmk.ebk.settings"]._get_current()
        if "coef" in fields_list:
            vals["coef"] = s.metal_coef or 1.80
        # Если в прайсе все цены нулевые — сразу включаем режим «От металла и метизов»,
        # чтобы менеджер сразу видел расчётные цены (но переключить можно в 1 клик).
        has_price = any(
            getattr(s, item["price_field"], 0.0) > 0 for item in EBK_CATALOG
        )
        if "calc_mode" in fields_list and not has_price:
            vals["calc_mode"] = "metal"

        if "line_ids" in fields_list:
            tmp = self.new(vals)
            rates = tmp._get_material_rates()
            cmds = []
            for seq, item in enumerate(EBK_CATALOG, start=1):
                cost_u, price_u = tmp._calc_item_economics(item["code"], rates=rates)
                cmds.append(Command.create({
                    "sequence": seq * 10,
                    "item_code": item["code"],
                    "name": item["short"],
                    "step_m": item["step_m"],
                    "weight_one": item["weight_kg"],
                    "length_m": 0.0,
                    "qty": 0,
                    "cost_unit": cost_u,
                    "price_unit": price_u,
                }))
            vals["line_ids"] = cmds
        return vals

    @api.onchange("settings_id")
    def _onchange_settings_id(self):
        if self.settings_id and self.settings_id.metal_coef:
            self.coef = self.settings_id.metal_coef
        self._recalc_lines()

    @api.onchange("calc_mode", "roof_type", "include_glukhar", "coef")
    def _onchange_params(self):
        self._recalc_lines()

    @api.onchange("show_all_colors")
    def _onchange_show_all_colors(self):
        if not self.show_all_colors and self.coating_id and not self.coating_id.is_favorite:
            self.coating_id = self._default_coating()

    @api.depends(
        "line_ids.qty", "line_ids.price_unit", "line_ids.weight_one",
        "roof_type", "include_glukhar", "settings_id",
    )
    def _compute_summary(self):
        for w in self:
            s = w.settings_id or self.env["pmk.ebk.settings"]._get_current(w._order_day())
            is_falts = w.roof_type == "falts"
            with_glukhar = (not is_falts) and bool(w.include_glukhar)
            clamps_per_sup = max(int(s.falts_clamps_per_support or 4), 1)

            total_qty = 0
            total_weight = 0.0
            amount_total = 0.0

            sheet_sqm = 0.0
            pipe_totals = {k: 0.0 for k in PIPE_LABELS}
            hw = {
                "Болт М6×16 (оцинк.)": 0,
                "Гайка М6 (оцинк.)": 0,
                "Шайба плоская М6": 0,
                "Болт М8×40 (оцинк.)": 0,
                "Гайка М8 (оцинк.)": 0,
                "Шайба плоская М8": 0,
                "Саморез кровельный 4,8×16": 0,
                "Саморез прессшайба 4,2×16 сверло": 0,
                "Прокладка EPDM 30×30×4": 0,
                "Прокладка EPDM 30×30×10": 0,
                "Шуруп-глухарь 8×60": 0,
                "Прижимная скоба для фальца": 0,
                "Болт М6×40 (под фальц)": 0,
            }

            for line in w.line_ids:
                q = int(line.qty or 0)
                if q <= 0 or line.item_code not in EBK_BY_CODE:
                    continue
                item = EBK_BY_CODE[line.item_code]
                total_qty += q
                total_weight += q * item["weight_kg"]
                amount_total += q * (line.price_unit or 0.0)

                sheet_sqm += q * (getattr(s, item["sheet_field"], 0.0) or 0.0)
                for pkey, pm in item["pipes"].items():
                    pipe_totals[pkey] += q * pm

                hw["Болт М6×16 (оцинк.)"] += q * item["bolt_m6x16"]
                hw["Гайка М6 (оцинк.)"] += q * item["bolt_m6x16"]
                hw["Шайба плоская М6"] += q * item["bolt_m6x16"] * 2
                hw["Болт М8×40 (оцинк.)"] += q * item["bolt_m8x40"]
                hw["Гайка М8 (оцинк.)"] += q * item["bolt_m8x40"]
                hw["Шайба плоская М8"] += q * item["bolt_m8x40"] * 2
                hw["Саморез кровельный 4,8×16"] += q * item["screw_48x16"]
                hw["Саморез прессшайба 4,2×16 сверло"] += q * item["screw_42x16"]

                if is_falts:
                    clamps = q * item["supports"] * clamps_per_sup
                    hw["Прижимная скоба для фальца"] += clamps
                    hw["Болт М6×40 (под фальц)"] += clamps
                    hw["Гайка М6 (оцинк.)"] += clamps
                    hw["Шайба плоская М6"] += clamps * 2
                else:
                    hw["Прокладка EPDM 30×30×4"] += q * item["epdm_4"]
                    hw["Прокладка EPDM 30×30×10"] += q * item["epdm_10"]
                    if with_glukhar:
                        hw["Шуруп-глухарь 8×60"] += q * item["glukhar"]

            w.total_qty = total_qty
            w.total_weight = round(total_weight, 1)
            w.amount_total = round(amount_total, 2)

            if total_qty <= 0:
                w.summary_html = Markup(
                    '<div class="text-muted small py-2">'
                    'Укажите количество комплектов или длину в метрах — ниже появится сводка по хлыстам труб, листу 1,5 мм и метизам.'
                    '</div>'
                )
                continue

            mat_rows = []
            if sheet_sqm > 0:
                sheets_cnt = math.ceil(sheet_sqm / 3.125)
                mat_rows.append(
                    f"<tr><td>Лист г/к 1,5 мм (1250×2500)</td>"
                    f"<td class='text-end'>{_fmt_float(sheet_sqm, 2)} м²</td>"
                    f"<td class='text-end fw-semibold'>{sheets_cnt} лист.</td></tr>"
                )
            for pkey, pm in pipe_totals.items():
                if pm > 0:
                    sticks = math.ceil(pm / 6.0)
                    mat_rows.append(
                        f"<tr><td>{escape(PIPE_LABELS[pkey])}</td>"
                        f"<td class='text-end'>{_fmt_float(pm, 1)} м</td>"
                        f"<td class='text-end fw-semibold'>{sticks} хл. (6 м)</td></tr>"
                    )

            hw_rows = [
                f"<tr><td>{escape(k)}</td><td class='text-end fw-semibold'>{_fmt_int(v)} шт</td></tr>"
                for k, v in hw.items() if v > 0
            ]

            w.summary_html = Markup(
                '<div class="row g-3 mt-1">'
                '  <div class="col-md-6">'
                '    <div class="fw-semibold small text-uppercase text-muted mb-1">Потребность в металле</div>'
                '    <table class="table table-sm table-borderless mb-0 small">'
                f'     <tbody>{"".join(mat_rows)}</tbody>'
                '    </table>'
                '  </div>'
                '  <div class="col-md-6">'
                '    <div class="fw-semibold small text-uppercase text-muted mb-1">Комплектация метизов и прокладок</div>'
                '    <table class="table table-sm table-borderless mb-0 small">'
                f'     <tbody>{"".join(hw_rows)}</tbody>'
                '    </table>'
                '  </div>'
                '</div>'
            )

    def action_open_settings(self):
        self.ensure_one()
        s = self.settings_id or self.env["pmk.ebk.settings"]._get_current(self._order_day())
        return {
            "type": "ir.actions.act_window",
            "name": _("Нормативы ЭБК"),
            "res_model": "pmk.ebk.settings",
            "res_id": s.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_add_to_order(self):
        """Добавить выбранные позиции ЭБК строками в счёт."""
        self.ensure_one()
        order = self.order_id
        if order.state in ("sale", "cancel"):
            raise UserError(_("Нельзя добавлять позиции в подтверждённый или отменённый счёт."))

        active_lines = self.line_ids.filtered(lambda l: (l.qty or 0) > 0)
        if not active_lines:
            raise UserError(_("Укажите количество хотя бы по одной позиции ЭБК."))

        tmpl = self.env.ref("pmk_orders.product_ebk_typical", raise_if_not_found=False)
        if not tmpl or not tmpl.product_variant_id:
            raise UserError(_("Не найден типовой товар «Элементы безопасности кровли (ЭБК)». Обновите модуль pmk_orders."))
        product = tmpl.product_variant_id
        uom = self.env.ref("uom.product_uom_unit", raise_if_not_found=False) or product.uom_id

        roof_lbl = "фальц" if self.roof_type == "falts" else "профлист/МЧ"
        glukhar_lbl = ", с глухарями 8×60" if (self.roof_type != "falts" and self.include_glukhar) else ""
        color_lbl = self.coating_id.name if self.coating_id else ""

        max_seq = max(order.order_line.mapped("sequence") or [10])
        Sol = self.env["sale.order.line"]
        for idx, line in enumerate(active_lines, start=1):
            item = EBK_BY_CODE[line.item_code]
            opts = [p for p in (item["tube_note"], roof_lbl + glukhar_lbl) if p]
            desc = f"{item['title']} ({', '.join(opts)})"
            if color_lbl:
                desc += f", {color_lbl}"
            Sol.create({
                "order_id": order.id,
                "sequence": max_seq + idx * 10,
                "product_id": product.id,
                "name": desc,
                "product_uom_qty": line.qty,
                "product_uom_id": uom.id,
                "price_unit": line.price_unit or 0.0,
            })

        return {"type": "ir.actions.act_window_close"}


class EbkInvoiceWizardLine(models.TransientModel):
    _name = "pmk.ebk.invoice.wizard.line"
    _description = "Строка подбора ЭБК"
    _order = "sequence, id"

    wizard_id = fields.Many2one("pmk.ebk.invoice.wizard", required=True, ondelete="cascade")
    sequence = fields.Integer(default=10)
    item_code = fields.Char("Код", required=True)
    name = fields.Char("Изделие", required=True)
    step_m = fields.Float("Шаг, м", digits=(6, 2))
    weight_one = fields.Float("Вес 1 шт, кг", digits=(8, 2))
    length_m = fields.Float(
        "Длина, м", digits=(8, 1), default=0.0,
        help="Необязательно: введите длину карниза/участка в метрах — количество комплектов рассчитается автоматически.",
    )
    qty = fields.Integer("Кол-во", default=0)
    weight_total = fields.Float("Вес, кг", digits=(10, 1), compute="_compute_totals")
    cost_unit = fields.Float("Себест., ₽", digits=(12, 0))
    price_unit = fields.Float("Цена, ₽", digits=(12, 2), default=0.0)
    price_subtotal = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_totals")

    @api.onchange("length_m")
    def _onchange_length_m(self):
        if self.length_m and self.length_m > 0 and self.step_m:
            self.qty = int(math.ceil(self.length_m / self.step_m))
        elif self.length_m == 0:
            pass

    @api.depends("qty", "weight_one", "price_unit")
    def _compute_totals(self):
        for rec in self:
            q = max(int(rec.qty or 0), 0)
            rec.weight_total = round(q * (rec.weight_one or 0.0), 1)
            rec.price_subtotal = round(q * (rec.price_unit or 0.0), 2)


class SaleOrderEbkPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "ebk",
            "label": _("ЭБК (элементы безопасности кровли)"),
            "icon": "fa-shield",
            "method": "action_pmk_add_ebk_wizard",
        })
        return items

    def action_pmk_add_ebk_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Элементы безопасности кровли (ЭБК)"),
            "res_model": "pmk.ebk.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }
