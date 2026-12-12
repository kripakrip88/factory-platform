# -*- coding: utf-8 -*-
"""Датированный справочник нормативов расчёта комплектации 3D-забора (2026-12-11).

Хранит нормы расхода (заглубление столбов, анкера на фланец, точки крепления по высоте,
рабочую длину бухты СББ, нитки проволоки, скобы СББ) и опциональные базовые цены
комплектующих. Поддерживает версионность по датам (date_from / date_to + «Новая версия»),
чтобы правки нормативов не меняли старые расчёты.
"""
from odoo import fields, models


class DoborCoatingFavorite(models.Model):
    _inherit = "pmk.dobor.coating"
    _order = "is_favorite desc, name"

    is_favorite = fields.Boolean(
        "Избранный", default=True,
        help="Отмеченные цвета предлагаются сразу в быстром списке; "
             "остальные доступны в расширенном списке («Все цвета»).",
    )


class FenceSettings(models.Model):
    _name = "pmk.fence.settings"
    _inherit = ["pmk.dated.normative.mixin"]
    _description = "Нормативы комплектации 3D-забора"
    _normative_title_prefix = "Нормативы 3D-забора"

    # ── Нормы расчёта столбов и крепежа ──────────────────────────────────
    embed_depth_mm = fields.Integer(
        "Заглубление столба в бетон, мм", default=1000,
        help="Сколько мм прибавляется к высоте панели для столба под бетонирование (обычно 800–1200 мм).",
    )
    flange_extra_mm = fields.Integer(
        "Запас столба на фланце, мм", default=100,
        help="Прибавка к высоте панели для столба с фланцем (под зазор от основания и крышку).",
    )
    anchors_per_flange = fields.Integer(
        "Анкеров на 1 фланец, шт", default=4,
        help="Количество анкерных болтов (М10/М12) на один столб с фланцем.",
    )
    fasteners_low = fields.Integer(
        "Креплений на столб (высота до 1,55 м)", default=3,
    )
    fasteners_mid = fields.Integer(
        "Креплений на столб (высота 1,56–2,10 м)", default=4,
    )
    fasteners_high = fields.Integer(
        "Креплений на столб (высота выше 2,10 м)", default=5,
    )

    # ── Нормы расчёта барьеров безопасности (СББ / проволока) ────────────
    sbb_roll_m = fields.Float(
        "Рабочая длина 1 бухты СББ, м", digits=(6, 1), default=10.0,
        help="Рекомендуемая длина растяжения одной бухты СББ «Егоза» (обычно 10–15 м).",
    )
    wire_strands = fields.Integer(
        "Ниток проволоки по периметру", default=2,
        help="Количество рядов натяжной/колючей проволоки для крепления СББ или козырька.",
    )
    sbb_clips_per_m = fields.Integer(
        "Скоб крепления СББ на 1 м", default=5,
        help="Количество скоб крепления СББ к натяжной проволоке на 1 пог. м периметра.",
    )

    # ── Базовые цены комплектующих (опционально; 0 = вписывается руками) ─
    price_panel = fields.Float("Панель 3D, ₽/шт", digits=(12, 2), default=0.0)
    price_post_concrete = fields.Float("Столб в бетон, ₽/шт", digits=(12, 2), default=0.0)
    price_post_flange = fields.Float("Столб на фланце, ₽/шт", digits=(12, 2), default=0.0)
    price_anchor = fields.Float("Анкерный болт, ₽/шт", digits=(12, 2), default=0.0)
    price_fastener = fields.Float("Хомут / скоба крепления, ₽/шт", digits=(12, 2), default=0.0)
    price_cap = fields.Float("Заглушка на столб, ₽/шт", digits=(12, 2), default=0.0)
    price_bracket_g = fields.Float("Кронштейн Г-образный, ₽/шт", digits=(12, 2), default=0.0)
    price_bracket_v = fields.Float("Кронштейн V-образный, ₽/шт", digits=(12, 2), default=0.0)
    price_sbb_roll = fields.Float("СББ «Егоза», ₽/бухта", digits=(12, 2), default=0.0)
    price_wire_m = fields.Float("Проволока натяжная/колючая, ₽/м", digits=(12, 2), default=0.0)
    price_sbb_clip = fields.Float("Скоба для СББ, ₽/шт", digits=(12, 2), default=0.0)
    price_wicket = fields.Float("Калитка, ₽/шт", digits=(12, 2), default=0.0)
    price_gate = fields.Float("Ворота, ₽/шт", digits=(12, 2), default=0.0)

    def _fasteners_per_post(self, height_mm):
        self.ensure_one()
        h = int(height_mm or 2030)
        if h <= 1550:
            return max(2, self.fasteners_low or 3)
        if h <= 2100:
            return max(2, self.fasteners_mid or 4)
        return max(2, self.fasteners_high or 5)
