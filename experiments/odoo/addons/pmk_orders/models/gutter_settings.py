# -*- coding: utf-8 -*-
"""Датированный справочник нормативов и прайса водосточной системы (2026-12-12).

Гибридная модель «Своё производство | Закупка (Профиль ДВ)»:
  • По умолчанию «Своё производство»: труба L=1250, желоб L=1250, держатель трубы, держатель желоба;
  • По умолчанию «Закупка (Профиль ДВ)»: воронки, колена (гофр./катаные), отметы, углы 90°,
    заглушки, воротнички — с реальными дилерскими ценами Цинк / RAL из прайса «Профиль ДВ»;
  • Для каждой позиции собственного производства хранится редактируемая спецификация заготовки
    (развёртка × длина, напр. 500×1250 для трубы d150 с возможностью правки на 506×1250),
    плюс поле «Шт с 1 листа (складская партия)» для серийного раскроя держателей в производстве.
"""
import json
from odoo import Command, api, fields, models

GUTTER_ITEMS = [
    ("gutter", "Желоб круглый L=1250 мм"),
    ("gutter_holder", "Держатель желоба круглый"),
    ("gutter_angle", "Угол круглого желоба 90° (внутр./наруж.)"),
    ("endcap", "Заглушка желоба круглая"),
    ("funnel_univ", "Воронка универсальная"),
    ("funnel_round", "Воронка круглого желоба"),
    ("collar", "Воротничок круглый"),
    ("pipe", "Труба круглая L=1250 мм"),
    ("pipe_holder_brick", "Держатель трубы (кирпич/дерево)"),
    ("pipe_holder_sandwich", "Держатель трубы (сэндвич-панель)"),
    ("elbow_corr_45", "Колено гофрированное 45/67°"),
    ("elbow_corr_90", "Колено гофрированное 90°"),
    ("outlet_corr", "Отмет гофрированный 45/67°"),
    ("elbow_roll_45", "Колено обводное катаное 45°"),
    ("elbow_roll_90", "Колено обводное катаное 90°"),
    ("outlet_roll", "Отмет катаный 45°"),
]

GUTTER_ITEM_LABEL = dict(GUTTER_ITEMS)

# Позиции, которые ПМК Парк производит самостоятельно по умолчанию
OWN_PRODUCTION_CODES = {"pipe", "gutter", "gutter_holder", "pipe_holder_brick", "pipe_holder_sandwich"}
HOLDER_CODES = {"gutter_holder", "pipe_holder_brick", "pipe_holder_sandwich"}

SOURCE_MODES = [
    ("make", "Своё пр-во"),
    ("buy", "Закупка"),
]

# Реальные дилерские цены из прайса «Профиль ДВ» (0,5 мм: цинк / RAL)
# Формат: (item_code, diameter, zinc, ral, blank_w, blank_l, batch_sheet_qty)
PROFIL_DV_SEED = [
    # Желоб круглый L=1250 (развёртка ≈ π*d/2 + 65 мм на бортики/завальцовку)
    ("gutter", 120, 239, 298, 250, 1250, 5),
    ("gutter", 150, 273, 328, 300, 1250, 4),
    ("gutter", 180, 301, 383, 350, 1250, 3),
    ("gutter", 200, 326, 421, 380, 1250, 3),
    # Угол круглого желоба 90°
    ("gutter_angle", 120, 438, 563, 0, 0, 0),
    ("gutter_angle", 150, 449, 535, 0, 0, 0),
    ("gutter_angle", 180, 491, 607, 0, 0, 0),
    ("gutter_angle", 200, 535, 640, 0, 0, 0),
    # Держатель желоба круглый (полоса/лист 3 мм, раскрой партией с 1 листа)
    ("gutter_holder", 120, 113, 113, 30, 350, 60),
    ("gutter_holder", 150, 113, 113, 30, 400, 55),
    ("gutter_holder", 180, 148, 148, 30, 450, 48),
    ("gutter_holder", 200, 160, 160, 30, 480, 44),
    # Воронка универсальная
    ("funnel_univ", 100, 349, 403, 0, 0, 0),
    ("funnel_univ", 120, 391, 453, 0, 0, 0),
    ("funnel_univ", 135, 393, 456, 0, 0, 0),
    ("funnel_univ", 150, 408, 499, 0, 0, 0),
    ("funnel_univ", 180, 444, 527, 0, 0, 0),
    ("funnel_univ", 200, 563, 675, 0, 0, 0),
    ("funnel_univ", 300, 1454, 1867, 0, 0, 0),
    # Воронка круглого желоба
    ("funnel_round", 100, 313, 369, 0, 0, 0),
    ("funnel_round", 120, 313, 369, 0, 0, 0),
    ("funnel_round", 150, 313, 369, 0, 0, 0),
    # Воротничок круглый
    ("collar", 100, 185, 211, 0, 0, 0),
    ("collar", 120, 209, 246, 0, 0, 0),
    ("collar", 150, 263, 312, 0, 0, 0),
    # Заглушка желоба круглая
    ("endcap", 120, 149, 179, 0, 0, 0),
    ("endcap", 150, 165, 181, 0, 0, 0),
    ("endcap", 180, 181, 214, 0, 0, 0),
    ("endcap", 200, 198, 233, 0, 0, 0),
    # Труба круглая L=1250 (для d150 — 500×1250, легко правится на 506×1250)
    ("pipe", 100, 305, 372, 345, 1250, 3),
    ("pipe", 120, 343, 396, 408, 1250, 3),
    ("pipe", 135, 379, 439, 455, 1250, 2),
    ("pipe", 150, 407, 481, 500, 1250, 2),
    ("pipe", 180, 471, 559, 595, 1250, 2),
    ("pipe", 200, 498, 628, 660, 1250, 1),
    ("pipe", 230, 578, 740, 755, 1250, 1),
    ("pipe", 250, 616, 792, 815, 1250, 1),
    ("pipe", 280, 681, 881, 910, 1250, 1),
    ("pipe", 300, 724, 940, 975, 1250, 1),
    # Держатели трубы (своё производство, партионный раскрой с листа 2-3 мм)
    ("pipe_holder_brick", 100, 120, 145, 30, 360, 56),
    ("pipe_holder_brick", 120, 125, 150, 30, 420, 48),
    ("pipe_holder_brick", 150, 140, 170, 30, 510, 40),
    ("pipe_holder_brick", 180, 160, 195, 30, 600, 34),
    ("pipe_holder_brick", 200, 175, 210, 30, 660, 30),
    ("pipe_holder_sandwich", 100, 145, 175, 30, 400, 50),
    ("pipe_holder_sandwich", 120, 150, 180, 30, 460, 44),
    ("pipe_holder_sandwich", 150, 170, 205, 30, 550, 36),
    ("pipe_holder_sandwich", 180, 190, 230, 30, 640, 30),
    ("pipe_holder_sandwich", 200, 205, 250, 30, 700, 28),
    # Колено гофрированное 45/67°
    ("elbow_corr_45", 100, 191, 214, 0, 0, 0),
    ("elbow_corr_45", 120, 242, 281, 0, 0, 0),
    ("elbow_corr_45", 150, 275, 344, 0, 0, 0),
    # Колено гофрированное 90°
    ("elbow_corr_90", 100, 269, 318, 0, 0, 0),
    ("elbow_corr_90", 120, 283, 325, 0, 0, 0),
    ("elbow_corr_90", 150, 305, 400, 0, 0, 0),
    # Отмет гофрированный 45/67°
    ("outlet_corr", 100, 220, 244, 0, 0, 0),
    ("outlet_corr", 120, 261, 294, 0, 0, 0),
    ("outlet_corr", 150, 298, 353, 0, 0, 0),
    # Колено обводное катаное 45°
    ("elbow_roll_45", 100, 223, 243, 0, 0, 0),
    ("elbow_roll_45", 120, 244, 266, 0, 0, 0),
    ("elbow_roll_45", 150, 276, 311, 0, 0, 0),
    ("elbow_roll_45", 180, 317, 342, 0, 0, 0),
    ("elbow_roll_45", 200, 347, 405, 0, 0, 0),
    ("elbow_roll_45", 250, 450, 478, 0, 0, 0),
    ("elbow_roll_45", 280, 493, 537, 0, 0, 0),
    ("elbow_roll_45", 300, 526, 576, 0, 0, 0),
    # Колено обводное катаное 90°
    ("elbow_roll_90", 100, 322, 338, 0, 0, 0),
    ("elbow_roll_90", 120, 344, 372, 0, 0, 0),
    ("elbow_roll_90", 150, 373, 416, 0, 0, 0),
    ("elbow_roll_90", 180, 469, 561, 0, 0, 0),
    ("elbow_roll_90", 200, 558, 693, 0, 0, 0),
    ("elbow_roll_90", 230, 608, 737, 0, 0, 0),
    ("elbow_roll_90", 250, 634, 760, 0, 0, 0),
    ("elbow_roll_90", 280, 705, 883, 0, 0, 0),
    ("elbow_roll_90", 300, 726, 907, 0, 0, 0),
    # Отмет катаный 45°
    ("outlet_roll", 100, 266, 290, 0, 0, 0),
    ("outlet_roll", 120, 289, 320, 0, 0, 0),
    ("outlet_roll", 150, 319, 344, 0, 0, 0),
    ("outlet_roll", 180, 365, 392, 0, 0, 0),
    ("outlet_roll", 200, 414, 451, 0, 0, 0),
    ("outlet_roll", 230, 472, 522, 0, 0, 0),
    ("outlet_roll", 250, 488, 545, 0, 0, 0),
]


def _find_sheet(env, stype, t_min, t_max):
    Sheet = env["pmk.metal.sheet"].sudo()
    rec = Sheet.search(
        [("sheet_type", "ilike", stype), ("thickness_mm", ">=", t_min), ("thickness_mm", "<=", t_max)],
        limit=1,
    )
    return rec or Sheet.search([("thickness_mm", ">=", t_min), ("thickness_mm", "<=", t_max)], limit=1)


class GutterSettings(models.Model):
    _name = "pmk.gutter.settings"
    _inherit = ["pmk.dated.normative.mixin"]
    _description = "Нормативы и прайс водосточной системы"
    _normative_title_prefix = "Нормативы водосточки"

    # ── Коэффициенты и геометрические нормы ──────────────────────────────
    buy_coef = fields.Float(
        "Коэф. наценки (закупка Профиль ДВ)", digits=(6, 2), default=1.30,
        help="Множитель на дилерскую цену Профиль ДВ для готовых закупаемых позиций.",
    )
    make_coef = fields.Float(
        "Коэф. наценки (своё пр-во)", digits=(6, 2), default=2.00,
        help="Множитель на себестоимость металла + работы для позиций собственного производства.",
    )
    gutter_holder_step_mm = fields.Integer("Шаг держателей желоба, мм", default=600)
    pipe_holder_step_mm = fields.Integer("Шаг держателей трубы, мм", default=1250)
    overlap_mm = fields.Integer("Нахлёст желоба / трубы, мм", default=50)

    # ── Металл и покраска для собственного производства ──────────────────
    sheet_thin_id = fields.Many2one(
        "pmk.metal.sheet", "Лист для труб и желобов (0,5 мм)",
        domain=[("sheet_type", "=", "Оцинкованный")],
    )
    sheet_holder_id = fields.Many2one(
        "pmk.metal.sheet", "Лист для держателей (2–3 мм)",
    )
    fallback_thin_sqm = fields.Float(
        "Резервная цена листа 0,5 мм, ₽/м²", digits=(10, 2), default=420.0,
    )
    fallback_holder_kg = fields.Float(
        "Резервная цена металла держателей, ₽/кг", digits=(10, 2), default=95.0,
    )
    paint_holder_price = fields.Float(
        "Порошковая покраска держателя RAL, ₽/шт", digits=(10, 2), default=25.0,
    )

    line_ids = fields.One2many(
        "pmk.gutter.settings.line", "settings_id", string="Прайс и спецификации", copy=True,
    )
    lines_json = fields.Text(
        "Таблица прайса и заготовок (JSON)",
        compute="_compute_lines_json",
        inverse="_inverse_lines_json",
    )

    @api.depends(
        "line_ids.item_code", "line_ids.diameter", "line_ids.default_source",
        "line_ids.buy_price_zinc", "line_ids.buy_price_ral",
        "line_ids.blank_width_mm", "line_ids.blank_length_mm",
        "line_ids.work_cost", "line_ids.batch_sheet_qty",
    )
    def _compute_lines_json(self):
        for rec in self:
            rows = [
                {
                    "id": l.id or 0,
                    "item_code": l.item_code,
                    "label": GUTTER_ITEM_LABEL.get(l.item_code, l.item_code),
                    "diameter": int(l.diameter or 0),
                    "default_source": l.default_source or "buy",
                    "buy_price_zinc": l.buy_price_zinc or 0.0,
                    "buy_price_ral": l.buy_price_ral or 0.0,
                    "blank_width_mm": l.blank_width_mm or 0.0,
                    "blank_length_mm": l.blank_length_mm or 0.0,
                    "work_cost": l.work_cost or 0.0,
                    "batch_sheet_qty": int(l.batch_sheet_qty or 0),
                }
                for l in rec.line_ids.sorted(key=lambda x: (x.sequence, x.id))
            ]
            rec.lines_json = json.dumps(rows, ensure_ascii=False)

    def _inverse_lines_json(self):
        valid_codes = set(GUTTER_ITEM_LABEL.keys())
        for rec in self:
            try:
                rows = json.loads(rec.lines_json or "[]")
            except (ValueError, TypeError):
                continue
            if not isinstance(rows, list):
                continue
            existing = {l.id: l for l in rec.line_ids}
            keep_ids = set()
            cmds = []
            for idx, r in enumerate(rows, start=1):
                code = r.get("item_code")
                dia = int(r.get("diameter") or 0)
                if code not in valid_codes or dia <= 0:
                    continue
                vals = {
                    "sequence": idx * 10,
                    "item_code": code,
                    "diameter": dia,
                    "default_source": "make" if r.get("default_source") == "make" else "buy",
                    "buy_price_zinc": float(r.get("buy_price_zinc") or 0.0),
                    "buy_price_ral": float(r.get("buy_price_ral") or 0.0),
                    "blank_width_mm": float(r.get("blank_width_mm") or 0.0),
                    "blank_length_mm": float(r.get("blank_length_mm") or 0.0),
                    "work_cost": float(r.get("work_cost") or 0.0),
                    "batch_sheet_qty": int(r.get("batch_sheet_qty") or 0),
                }
                lid = int(r.get("id") or 0)
                if lid and lid in existing:
                    keep_ids.add(lid)
                    cmds.append(Command.update(lid, vals))
                else:
                    cmds.append(Command.create(vals))
            for lid in existing:
                if lid not in keep_ids:
                    cmds.append(Command.delete(lid))
            if cmds:
                rec.line_ids = cmds

    @api.model
    def _default_initial_vals(self):
        vals = super()._default_initial_vals()
        thin = _find_sheet(self.env, "Оцинкованный", 0.48, 0.55)
        holder = _find_sheet(self.env, "Гладкий", 2.0, 3.1)
        cmds = []
        for idx, (code, dia, pz, pral, bw, bl, bsq) in enumerate(PROFIL_DV_SEED, start=1):
            cmds.append(Command.create({
                "sequence": idx * 10,
                "item_code": code,
                "diameter": dia,
                "default_source": "make" if code in OWN_PRODUCTION_CODES else "buy",
                "buy_price_zinc": pz,
                "buy_price_ral": pral,
                "blank_width_mm": bw,
                "blank_length_mm": bl,
                "work_cost": 45.0 if code in ("pipe", "gutter") else (25.0 if code in HOLDER_CODES else 0.0),
                "batch_sheet_qty": bsq,
            }))
        vals.update({
            "sheet_thin_id": thin.id if thin else False,
            "sheet_holder_id": holder.id if holder else False,
            "line_ids": cmds,
            "note": "Заполнено по дилерскому прайсу «Профиль ДВ» (0,5 мм Цинк / RAL) "
                    "+ базовые развёртки собственного производства (труба d150 = 500×1250, легко правится на 506×1250).",
        })
        return vals

    def _find_line(self, item_code, diameter):
        self.ensure_one()
        dia = int(diameter or 150)
        exact = self.line_ids.filtered(lambda l: l.item_code == item_code and l.diameter == dia)
        if exact:
            return exact[0]
        # Ближайший диаметр для этой позиции (например, для воронки/желоба)
        same = self.line_ids.filtered(lambda l: l.item_code == item_code)
        if same:
            return min(same, key=lambda l: abs((l.diameter or 0) - dia))
        return self.env["pmk.gutter.settings.line"]


class GutterSettingsLine(models.Model):
    _name = "pmk.gutter.settings.line"
    _description = "Строка нормативов и прайса водосточной системы"
    _order = "item_code, diameter, id"

    settings_id = fields.Many2one("pmk.gutter.settings", required=True, ondelete="cascade")
    sequence = fields.Integer(default=10)
    item_code = fields.Selection(GUTTER_ITEMS, "Позиция", required=True)
    diameter = fields.Integer("Ø, мм", required=True, default=150)
    default_source = fields.Selection(SOURCE_MODES, "Источник по ум.", required=True, default="buy")

    # Закупка (Профиль ДВ)
    buy_price_zinc = fields.Float("Дилер Цинк, ₽", digits=(10, 2), default=0.0)
    buy_price_ral = fields.Float("Дилер RAL, ₽", digits=(10, 2), default=0.0)

    # Своё производство (редактируемая спецификация)
    blank_width_mm = fields.Float(
        "Развёртка, мм", digits=(8, 1), default=0.0,
        help="Ширина заготовки / развёртка листа в мм (напр. 500 или 506 мм для трубы Ø150).",
    )
    blank_length_mm = fields.Float(
        "Длина загот., мм", digits=(8, 1), default=0.0,
        help="Длина заготовки в мм (1250 мм для труб и желобов; длина полосы для держателей).",
    )
    work_cost = fields.Float("Работа, ₽/шт", digits=(10, 2), default=0.0)
    batch_sheet_qty = fields.Integer(
        "Шт с 1 листа", default=0,
        help="Складская партия с 1 стандартного листа (для будущего блока серийного производства держателей).",
    )
