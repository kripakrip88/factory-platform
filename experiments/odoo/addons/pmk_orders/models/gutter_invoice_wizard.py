# -*- coding: utf-8 -*-
"""Гибридный калькулятор подбора водосточной системы в счёт (2026-12-12).

Реализует схему «Своё производство | Закупка (Профиль ДВ)» по каждой позиции:
  • Менеджер выбирает диаметр (Ø100–300 мм), цвет покрытия (Цинк / RAL),
    тип колен (гофрированные / катаные) и тип держателя трубы (кирпич / сэндвич);
  • Может быстро заполнить количества по геометрии кровли (карниз, высота, стояки, углы)
    либо сразу ввести количества в таблице;
  • По любой строке можно в 1 клик переключить «Своё пр-во» ↔ «Закупка (Профиль ДВ)»
    и скорректировать развёртку заготовки прямо в строке (напр., труба Ø150: 500 → 506×1250);
  • Внизу автоматически формируются два списка:
    1) «Закупить готовое (Профиль ДВ)» с дилерской суммой закупки;
    2) «В своё производство» с точными размерами рубки заготовок (и отметкой о складской партии держателей).
"""
import math
from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from .dated_normative_mixin import ceil_rub, default_coating, order_day, sheet_price_sqm
from .gutter_settings import (
    GUTTER_ITEM_LABEL,
    GUTTER_ITEMS,
    HOLDER_CODES,
    OWN_PRODUCTION_CODES,
    SOURCE_MODES,
)

GUTTER_DIAMETERS = [
    ("120", "Ø120"),
    ("150", "Ø150"),
    ("180", "Ø180"),
    ("200", "Ø200"),
]

PIPE_DIAMETERS = [
    ("100", "Ø100"),
    ("120", "Ø120"),
    ("135", "Ø135"),
    ("150", "Ø150"),
    ("180", "Ø180"),
    ("200", "Ø200"),
    ("230", "Ø230"),
    ("250", "Ø250"),
    ("280", "Ø280"),
    ("300", "Ø300"),
]

# Позиции, которые относятся к верхнему контуру (берут Ø желоба)
GUTTER_CONTOUR_CODES = {"gutter", "gutter_holder", "gutter_angle", "endcap"}
# Воронки: при разных диаметрах желоба и трубы показываем переход Øжелоба/Øтрубы
FUNNEL_CODES = {"funnel_round"}

ELBOW_TYPES = [
    ("corr", "Гофрированные"),
    ("roll", "Катаные (обводные)"),
]

PIPE_HOLDER_TYPES = [
    ("brick", "Кирпич / дерево"),
    ("sandwich", "Сэндвич-панель"),
]


def _fmt_int(val):
    return "{:,.0f}".format(round(val or 0)).replace(",", " ")


def _fmt_float(val, digits=1):
    return ("{:,.%df}" % digits).format(val or 0.0).replace(",", " ").replace(".", ",")


def _fmt_mm(val):
    v = float(val or 0.0)
    return str(int(round(v))) if abs(v - round(v)) < 1e-6 else _fmt_float(v, 1)


class GutterInvoiceWizard(models.TransientModel):
    _name = "pmk.gutter.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("buy_coef", "make_coef")
    _description = "Подбор водосточной системы в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")
    settings_id = fields.Many2one(
        "pmk.gutter.settings", "Нормативы водосточки",
        default=lambda self: self._default_settings(),
    )

    gutter_diameter = fields.Selection(
        GUTTER_DIAMETERS, "Ø желоба", required=True, default="150",
        help="Диаметр желоба, держателей желоба, углов 90° и заглушек.",
    )
    pipe_diameter = fields.Selection(
        PIPE_DIAMETERS, "Ø трубы", required=True, default="150",
        help="Диаметр труб, воронок, воротничков, держателей трубы, колен и отметов.",
    )
    coating_id = fields.Many2one(
        "pmk.dobor.coating", "Цвет / покрытие", required=True,
        default=lambda self: default_coating(self.env, preferred_ral="8017"),
    )
    elbow_type = fields.Selection(
        ELBOW_TYPES, "Колена и отметы", required=True, default="corr",
    )
    pipe_holder_type = fields.Selection(
        PIPE_HOLDER_TYPES, "Держатель трубы", required=True, default="brick",
    )
    buy_coef = fields.Float(
        "Коэф. закупки", digits=(6, 2), default=1.30,
        help="Наценка на дилерскую цену Профиль ДВ для закупаемых позиций.",
    )
    make_coef = fields.Float(
        "Коэф. пр-ва", digits=(6, 2), default=2.00,
        help="Наценка на себестоимость (металл + покраска + работа) для позиций собственного производства.",
    )

    # Необязательный быстрый автоподбор по геометрии здания
    eaves_m = fields.Float("Карниз, м", digits=(8, 1), default=0.0)
    height_m = fields.Float("Высота, м", digits=(8, 1), default=0.0)
    downspouts = fields.Integer("Стояков", default=0)
    corners_qty = fields.Integer("Углов 90°", default=0)
    endcaps_qty = fields.Integer("Заглушек", default=0)

    line_ids = fields.One2many("pmk.gutter.invoice.wizard.line", "wizard_id", string="Комплектация")
    total_qty = fields.Integer("Всего позиций, шт", compute="_compute_summary")
    buy_total = fields.Float("Закупка (дилер), ₽", digits=(12, 2), compute="_compute_summary")
    amount_total = fields.Float("Итого клиенту, ₽", digits=(12, 2), compute="_compute_summary")
    summary_html = fields.Html("Сводка: закупка и своё производство", compute="_compute_summary", sanitize=False)

    def _order_day(self):
        return order_day(self)

    def _default_settings(self):
        return self.env["pmk.gutter.settings"]._get_current(self._order_day()).id

    def _is_ral_coating(self):
        c = self.coating_id
        if not c:
            return False
        if c.ral_code:
            return True
        return "цинк" not in (c.name or "").lower()

    def _active_item_codes(self):
        """Упорядоченный список кодов позиций с учётом выбранного типа колен и держателей."""
        holder_pipe = "pipe_holder_sandwich" if self.pipe_holder_type == "sandwich" else "pipe_holder_brick"
        if self.elbow_type == "roll":
            elbows = ["elbow_roll_45", "elbow_roll_90", "outlet_roll"]
        else:
            elbows = ["elbow_corr_45", "elbow_corr_90", "outlet_corr"]
        return [
            "gutter",
            "gutter_holder",
            "gutter_angle",
            "endcap",
            "funnel_univ",
            "funnel_round",
            "collar",
            "pipe",
            holder_pipe,
            *elbows,
        ]

    def _get_rates(self):
        """Справочные ставки металла и настроек на дату счёта."""
        s = self.settings_id or self.env["pmk.gutter.settings"]._get_current(self._order_day())
        day = self._order_day()
        # Тонкий лист 0,5 мм (₽/м²)
        thin_sqm = 0.0
        if s.sheet_thin_id:
            thin_sqm, _mps = sheet_price_sqm(s.sheet_thin_id, day)
        if not thin_sqm:
            thin_sqm = s.fallback_thin_sqm or 420.0
        # Лист для держателей 2–3 мм (₽/м²)
        holder_sqm = 0.0
        if s.sheet_holder_id:
            holder_sqm, _hmps = sheet_price_sqm(
                s.sheet_holder_id, day, fallback_kg=(s.fallback_holder_kg or 95.0),
            )
        if not holder_sqm:
            holder_sqm = 23.55 * (s.fallback_holder_kg or 95.0)
        return s, thin_sqm, holder_sqm

    def _item_diameter(self, item_code):
        if item_code in GUTTER_CONTOUR_CODES:
            return int(self.gutter_diameter or 150)
        return int(self.pipe_diameter or 150)

    def _item_display_name(self, item_code):
        base = GUTTER_ITEM_LABEL.get(item_code, item_code)
        gd = int(self.gutter_diameter or 150)
        pd = int(self.pipe_diameter or 150)
        if item_code in FUNNEL_CODES and gd != pd:
            return f"{base} Ø{gd}/{pd}"
        dia = gd if item_code in GUTTER_CONTOUR_CODES else pd
        return f"{base} Ø{dia}"

    _GUTTER_SKU_PREFIX = {
        "elbow_corr_45": "GUT-GK",
        "elbow_corr_90": "GUT-GK90",
        "outlet_corr": "GUT-GO",
        "funnel_univ": "GUT-VR",
        "funnel_round": "GUT-VRZ",
        "collar": "GUT-VT",
        "endcap": "GUT-ZG",
        "gutter_angle": "GUT-UG",
        "elbow_roll_45": "GUT-KR45",
        "elbow_roll_90": "GUT-KR90",
        "outlet_roll": "GUT-OR",
    }

    def _live_supplier_price(self, item_code, dia, is_ral):
        """Актуальная закупочная цена из «Цен поставщиков» (product.supplierinfo) по SKU типовой водосточки."""
        prefix = self._GUTTER_SKU_PREFIX.get(item_code)
        if not prefix:
            return 0.0
        sku = "%s-%d-%s" % (prefix, int(dia or 150), "RAL" if is_ral else "ZN")
        day = self._order_day()
        cache = self.env.cr.cache.setdefault("_pmk_gutter_si_cache", {})
        if day not in cache:
            # Одним запросом загружаем актуальные цены всех карточек GUT-% (быстро, без N+1)
            SI = self.env["product.supplierinfo"].sudo()
            rows = SI.search(
                [("product_tmpl_id.default_code", "=like", "GUT-%"), ("price", ">", 0)],
                order="date_start desc, id desc",
            )
            by_sku = {}
            for r in rows:
                code = r.product_tmpl_id.default_code
                if not code:
                    continue
                active = (not r.date_start or r.date_start <= day) and (not r.date_end or r.date_end >= day)
                price = float(r.price) * (1.0 - float(r.discount or 0.0) / 100.0)
                if active and code not in by_sku:
                    by_sku[code] = price
                elif (code + ":fallback") not in by_sku:
                    by_sku[code + ":fallback"] = price
            cache[day] = by_sku
        by_sku = cache[day]
        return float(by_sku.get(sku) or by_sku.get(sku + ":fallback") or 0.0)

    def _calc_line_economics(self, item_code, source_mode, blank_w, blank_l, rates=None):
        """Вернуть (cost_unit, price_unit) для 1 шт позиции."""
        s, thin_sqm, holder_sqm = rates or self._get_rates()
        dia = self._item_diameter(item_code)
        sline = s._find_line(item_code, dia)
        is_ral = self._is_ral_coating()

        dealer_price = self._live_supplier_price(item_code, dia, is_ral)
        if not dealer_price and sline:
            dealer_price = (sline.buy_price_ral if is_ral else sline.buy_price_zinc) or sline.buy_price_zinc or 0.0

        if source_mode == "buy":
            cost_u = round(dealer_price, 2)
            coef = self.buy_coef if self.buy_coef and self.buy_coef > 0 else (s.buy_coef or 1.30)
            return cost_u, ceil_rub(cost_u * coef)

        # Своё производство: площадь заготовки × цена листа + покраска (для держателей RAL) + работа
        area_sqm = (float(blank_w or 0.0) / 1000.0) * (float(blank_l or 0.0) / 1000.0)
        work_cost = sline.work_cost if sline else 0.0
        if area_sqm > 0:
            if item_code in HOLDER_CODES:
                paint = (s.paint_holder_price or 0.0) if is_ral else 0.0
                cost_u = round(area_sqm * holder_sqm + paint + work_cost, 2)
            else:
                cost_u = round(area_sqm * thin_sqm + work_cost, 2)
        else:
            # Если заготовка не задана — ориентируемся на дилерскую цену как базу
            cost_u = round(dealer_price, 2)

        coef = self.make_coef if self.make_coef and self.make_coef > 0 else (s.make_coef or 2.00)
        return cost_u, ceil_rub(cost_u * coef)

    def _build_line_vals(self, codes, prev_map=None, rates=None, reset_blanks=False):
        """Собрать список команд для line_ids, сохраняя введённые qty и выбор источника."""
        prev_map = prev_map or {}
        s, _thin, _holder = rates or self._get_rates()
        cmds = []
        for idx, code in enumerate(codes, start=1):
            dia = self._item_diameter(code)
            sline = s._find_line(code, dia)
            prev = prev_map.get(code)
            if prev:
                source_mode = prev["source_mode"]
                qty = prev["qty"]
                if reset_blanks:
                    bw = sline.blank_width_mm if sline else 0.0
                    bl = sline.blank_length_mm if sline else 0.0
                else:
                    bw = prev["blank_width_mm"]
                    bl = prev["blank_length_mm"]
            else:
                source_mode = sline.default_source if sline else ("make" if code in OWN_PRODUCTION_CODES else "buy")
                qty = 0
                bw = sline.blank_width_mm if sline else 0.0
                bl = sline.blank_length_mm if sline else 0.0

            cost_u, price_u = self._calc_line_economics(code, source_mode, bw, bl, rates=rates)
            cmds.append(Command.create({
                "sequence": idx * 10,
                "item_code": code,
                "name": self._item_display_name(code),
                "source_mode": source_mode,
                "qty": qty,
                "blank_width_mm": bw,
                "blank_length_mm": bl,
                "batch_sheet_qty": sline.batch_sheet_qty if sline else 0,
                "cost_unit": cost_u,
                "price_unit": price_u,
            }))
        return cmds

    def _snapshot_lines(self):
        """Сохранить текущие значения строк по item_code (и по группе колен/держателей)."""
        snap = {}
        for l in self.line_ids:
            snap[l.item_code] = {
                "source_mode": l.source_mode,
                "qty": l.qty,
                "blank_width_mm": l.blank_width_mm,
                "blank_length_mm": l.blank_length_mm,
            }
        # Перенос количества при переключении гофр ↔ катаные или кирпич ↔ сэндвич
        pairs = [
            ("pipe_holder_brick", "pipe_holder_sandwich"),
            ("elbow_corr_45", "elbow_roll_45"),
            ("elbow_corr_90", "elbow_roll_90"),
            ("outlet_corr", "outlet_roll"),
        ]
        for a, b in pairs:
            if a in snap and b not in snap:
                snap[b] = dict(snap[a])
            elif b in snap and a not in snap:
                snap[a] = dict(snap[b])
        return snap

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        s = (
            self.env["pmk.gutter.settings"].browse(vals["settings_id"])
            if vals.get("settings_id")
            else self.env["pmk.gutter.settings"]._get_current()
        )
        if "buy_coef" in fields_list:
            vals["buy_coef"] = s.buy_coef or 1.30
        if "make_coef" in fields_list:
            vals["make_coef"] = s.make_coef or 2.00
        if "line_ids" in fields_list:
            tmp = self.new(vals)
            rates = tmp._get_rates()
            vals["line_ids"] = tmp._build_line_vals(tmp._active_item_codes(), rates=rates)
        return vals

    @api.onchange("settings_id")
    def _onchange_settings_id(self):
        if self.settings_id:
            if self.settings_id.buy_coef:
                self.buy_coef = self.settings_id.buy_coef
            if self.settings_id.make_coef:
                self.make_coef = self.settings_id.make_coef
        self._recalc_all_lines(reset_blanks=True)

    @api.onchange("gutter_diameter", "pipe_diameter")
    def _onchange_diameter(self):
        self._recalc_all_lines(reset_blanks=True)

    @api.onchange("coating_id", "buy_coef", "make_coef")
    def _onchange_pricing_params(self):
        self._recalc_all_lines(reset_blanks=False)

    @api.onchange("elbow_type", "pipe_holder_type")
    def _onchange_variant_types(self):
        snap = self._snapshot_lines()
        rates = self._get_rates()
        self.line_ids = [Command.clear()] + self._build_line_vals(
            self._active_item_codes(), prev_map=snap, rates=rates, reset_blanks=True,
        )

    @api.onchange("eaves_m", "height_m", "downspouts", "corners_qty", "endcaps_qty")
    def _onchange_geometry(self):
        """Авторасчёт количеств по длине карниза, высоте здания и числу стояков."""
        eaves = max(float(self.eaves_m or 0.0), 0.0)
        height = max(float(self.height_m or 0.0), 0.0)
        spouts = max(int(self.downspouts or 0), 0)
        corners = max(int(self.corners_qty or 0), 0)
        endcaps = max(int(self.endcaps_qty or 0), 0)
        if not any((eaves, height, spouts, corners, endcaps)):
            return

        s = self.settings_id or self.env["pmk.gutter.settings"]._get_current(self._order_day())
        eff_len_m = max((1250 - (s.overlap_mm or 50)) / 1000.0, 0.5)
        gh_step_m = max((s.gutter_holder_step_mm or 600) / 1000.0, 0.2)
        ph_step_m = max((s.pipe_holder_step_mm or 1250) / 1000.0, 0.3)

        qty_map = {
            "gutter": math.ceil(eaves / eff_len_m) if eaves > 0 else 0,
            "gutter_holder": (math.ceil(eaves / gh_step_m) + 1) if eaves > 0 else 0,
            "gutter_angle": corners,
            "endcap": endcaps,
            "funnel_univ": spouts,
            "pipe": spouts * math.ceil(height / eff_len_m) if (spouts > 0 and height > 0) else 0,
            "pipe_holder_brick": spouts * max(2, math.ceil(height / ph_step_m) + 1) if (spouts > 0 and height > 0) else 0,
            "pipe_holder_sandwich": spouts * max(2, math.ceil(height / ph_step_m) + 1) if (spouts > 0 and height > 0) else 0,
            "elbow_corr_45": spouts * 2 if spouts > 0 else 0,
            "elbow_roll_45": spouts * 2 if spouts > 0 else 0,
            "outlet_corr": spouts,
            "outlet_roll": spouts,
        }
        for line in self.line_ids:
            if line.item_code in qty_map:
                line.qty = qty_map[line.item_code]

    def _recalc_all_lines(self, reset_blanks=False):
        rates = self._get_rates()
        s = rates[0]
        for line in self.line_ids:
            dia = self._item_diameter(line.item_code)
            sline = s._find_line(line.item_code, dia)
            line.name = self._item_display_name(line.item_code)
            if reset_blanks and sline:
                line.blank_width_mm = sline.blank_width_mm
                line.blank_length_mm = sline.blank_length_mm
                line.batch_sheet_qty = sline.batch_sheet_qty
            cost_u, price_u = self._calc_line_economics(
                line.item_code, line.source_mode, line.blank_width_mm, line.blank_length_mm, rates=rates,
            )
            line.cost_unit = cost_u
            line.price_unit = price_u

    @api.depends(
        "line_ids.qty", "line_ids.source_mode", "line_ids.blank_width_mm",
        "line_ids.blank_length_mm", "line_ids.cost_unit", "line_ids.price_unit",
        "line_ids.batch_sheet_qty", "gutter_diameter", "pipe_diameter", "coating_id",
    )
    def _compute_summary(self):
        for w in self:
            total_qty = 0
            buy_total = 0.0
            amount_total = 0.0
            buy_rows = []
            make_rows = []
            total_thin_sqm = 0.0
            total_holder_pcs = 0

            for line in w.line_ids:
                q = max(int(line.qty or 0), 0)
                if q <= 0:
                    continue
                total_qty += q
                amount_total += q * (line.price_unit or 0.0)

                if line.source_mode == "buy":
                    line_buy = q * (line.cost_unit or 0.0)
                    buy_total += line_buy
                    buy_rows.append(
                        f"<tr>"
                        f"<td>{escape(line.name)}</td>"
                        f"<td class='text-end text-nowrap'>{q} шт</td>"
                        f"<td class='text-end text-nowrap text-muted'>{_fmt_int(line.cost_unit)} ₽</td>"
                        f"<td class='text-end text-nowrap fw-semibold'>{_fmt_int(line_buy)} ₽</td>"
                        f"</tr>"
                    )
                else:
                    bw = float(line.blank_width_mm or 0.0)
                    bl = float(line.blank_length_mm or 0.0)
                    if bw > 0 and bl > 0:
                        area = q * (bw / 1000.0) * (bl / 1000.0)
                        spec = f"{_fmt_mm(bw)}×{_fmt_mm(bl)} мм"
                        if line.item_code in HOLDER_CODES:
                            total_holder_pcs += q
                            batch_note = (
                                f" (с 1 листа: {line.batch_sheet_qty} шт)"
                                if line.batch_sheet_qty else ""
                            )
                            detail = f"{spec}{batch_note}"
                        else:
                            total_thin_sqm += area
                            detail = f"{spec} · {_fmt_float(area, 2)} м²"
                    else:
                        detail = "развёртка не задана"
                    make_rows.append(
                        f"<tr>"
                        f"<td>{escape(line.name)}</td>"
                        f"<td class='text-end text-nowrap fw-semibold'>{q} шт</td>"
                        f"<td class='text-end text-muted'>{escape(detail)}</td>"
                        f"</tr>"
                    )

            w.total_qty = total_qty
            w.buy_total = round(buy_total, 2)
            w.amount_total = round(amount_total, 2)

            if total_qty <= 0:
                w.summary_html = Markup(
                    '<div class="text-muted small py-2">'
                    'Введите геометрию кровли выше или количества в таблице — здесь появятся два списка: '
                    'что закупить у «Профиль ДВ» и какие заготовки рубить в своё производство.'
                    '</div>'
                )
                continue

            buy_body = (
                "".join(buy_rows)
                + f"<tr class='border-top'><td colspan='3' class='text-muted'>Итого закупка (дилер):</td>"
                f"<td class='text-end fw-bold text-nowrap'>{_fmt_int(buy_total)} ₽</td></tr>"
                if buy_rows
                else "<tr><td class='text-muted'>Нет закупаемых позиций</td></tr>"
            )

            make_footer = ""
            if total_thin_sqm > 0:
                # 1 п.м. рулона 1250 мм = 1.25 м², 1 стандартный лист 1250×2500 = 3.125 м²
                coil_lm = total_thin_sqm / 1.25
                sheets = math.ceil(total_thin_sqm / 3.125)
                make_footer += (
                    f"<tr class='border-top'><td colspan='2' class='text-muted'>Лист 0,5 мм (1250 мм):</td>"
                    f"<td class='text-end fw-semibold'>{_fmt_float(total_thin_sqm, 2)} м² "
                    f"({sheets} лист. / {_fmt_float(coil_lm, 1)} п.м.)</td></tr>"
                )
            if total_holder_pcs > 0:
                make_footer += (
                    f"<tr><td colspan='3' class='text-muted fst-italic'>"
                    f"Держатели ({total_holder_pcs} шт) — в производстве режутся партией на склад с целого листа."
                    f"</td></tr>"
                )
            make_body = (
                "".join(make_rows) + make_footer
                if make_rows
                else "<tr><td class='text-muted'>Нет позиций собственного производства</td></tr>"
            )

            w.summary_html = Markup(
                '<div class="row g-3 mt-1">'
                '  <div class="col-md-6">'
                '    <div class="fw-semibold small text-uppercase text-muted mb-1">'
                '      Закупить готовое (Профиль ДВ)'
                '    </div>'
                '    <table class="table table-sm table-borderless mb-0 small">'
                f'     <tbody>{buy_body}</tbody>'
                '    </table>'
                '  </div>'
                '  <div class="col-md-6">'
                '    <div class="fw-semibold small text-uppercase text-muted mb-1">'
                '      В своё производство (заказ рубки / склад)'
                '    </div>'
                '    <table class="table table-sm table-borderless mb-0 small">'
                f'     <tbody>{make_body}</tbody>'
                '    </table>'
                '  </div>'
                '</div>'
            )

    def action_open_settings(self):
        self.ensure_one()
        s = self.settings_id or self.env["pmk.gutter.settings"]._get_current(self._order_day())
        return {
            "type": "ir.actions.act_window",
            "name": _("Нормативы водосточки"),
            "res_model": "pmk.gutter.settings",
            "res_id": s.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_add_to_order(self):
        """Добавить выбранные позиции водосточной системы строками в счёт."""
        self.ensure_one()
        order = self.order_id
        if order.state in ("sale", "cancel"):
            raise UserError(_("Нельзя добавлять позиции в подтверждённый или отменённый счёт."))

        active_lines = self.line_ids.filtered(lambda l: (l.qty or 0) > 0)
        if not active_lines:
            raise UserError(_("Укажите количество хотя бы по одной позиции водосточной системы."))

        tmpl = self.env.ref("pmk_orders.product_gutter_typical", raise_if_not_found=False)
        if not tmpl or not tmpl.product_variant_id:
            raise UserError(_("Не найден типовой товар «Водосточная система». Обновите модуль pmk_orders."))
        product = tmpl.product_variant_id
        uom = self.env.ref("uom.product_uom_unit", raise_if_not_found=False) or product.uom_id

        color_lbl = self.coating_id.name if self.coating_id else ""

        max_seq = max(order.order_line.mapped("sequence") or [10])
        Sol = self.env["sale.order.line"]
        for idx, line in enumerate(active_lines, start=1):
            parts = [line.name]
            if color_lbl:
                parts.append(color_lbl)
            desc = ", ".join(parts)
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


class GutterInvoiceWizardLine(models.TransientModel):
    _name = "pmk.gutter.invoice.wizard.line"
    _description = "Строка подбора водосточной системы"
    _order = "sequence, id"

    wizard_id = fields.Many2one("pmk.gutter.invoice.wizard", required=True, ondelete="cascade")
    sequence = fields.Integer(default=10)
    item_code = fields.Selection(GUTTER_ITEMS, "Код", required=True)
    name = fields.Char("Позиция", required=True)
    source_mode = fields.Selection(SOURCE_MODES, "Источник", required=True, default="buy")
    qty = fields.Integer("Кол-во", default=0)
    blank_width_mm = fields.Float("Разв., мм", digits=(8, 1), default=0.0)
    blank_length_mm = fields.Float("Длина, мм", digits=(8, 1), default=0.0)
    batch_sheet_qty = fields.Integer("Шт с листа", default=0)
    cost_unit = fields.Float("Себест./Дилер, ₽", digits=(12, 0), default=0.0)
    price_unit = fields.Float("Цена, ₽", digits=(12, 2), default=0.0)
    price_subtotal = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_subtotal")

    @api.onchange("source_mode", "blank_width_mm", "blank_length_mm")
    def _onchange_source_or_blank(self):
        w = self.wizard_id
        if not w or not self.item_code:
            return
        if self.source_mode == "make" and not self.blank_width_mm:
            s = w.settings_id or self.env["pmk.gutter.settings"]._get_current(w._order_day())
            sline = s._find_line(self.item_code, w._item_diameter(self.item_code))
            if sline and sline.blank_width_mm:
                self.blank_width_mm = sline.blank_width_mm
                self.blank_length_mm = sline.blank_length_mm or 1250.0
        cost_u, price_u = w._calc_line_economics(
            self.item_code, self.source_mode, self.blank_width_mm, self.blank_length_mm,
        )
        self.cost_unit = cost_u
        self.price_unit = price_u

    @api.depends("qty", "price_unit")
    def _compute_subtotal(self):
        for rec in self:
            q = max(int(rec.qty or 0), 0)
            rec.price_subtotal = round(q * (rec.price_unit or 0.0), 2)


class SaleOrderGutterPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "gutter",
            "label": _("Водосточная система"),
            "icon": "fa-tint",
            "method": "action_pmk_add_gutter_wizard",
        })
        return items

    def action_pmk_add_gutter_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Водосточная система"),
            "res_model": "pmk.gutter.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }
