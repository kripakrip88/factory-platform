# -*- coding: utf-8 -*-
from odoo import api, fields, models

_SCORE_1_5 = [
    ("1", "1"),
    ("2", "2"),
    ("3", "3"),
    ("4", "4"),
    ("5", "5"),
]


class ResPartner(models.Model):
    _inherit = "res.partner"

    pmk_warehouse_type = fields.Selection(
        [("closed", "Закрытый"), ("open", "Открытый")],
        string="Тип склада",
        help="Закрытый склад (сухой металл без ржавчины) или открытая площадка.",
    )
    pmk_distance_score = fields.Selection(
        _SCORE_1_5,
        string="Отдалённость",
        help="От 1 (далеко) до 5 (рядом с цехом).",
    )
    pmk_loading_score = fields.Selection(
        _SCORE_1_5,
        string="Время погрузки",
        help="От 1 (долгие очереди) до 5 (грузят быстро).",
    )
    pmk_deferral_days = fields.Integer(
        string="Отсрочка, дн.",
        default=0,
        help="Количество дней отсрочки платежа (0 — предоплата).",
    )
    pmk_loyalty_score = fields.Selection(
        _SCORE_1_5,
        string="Лояльность",
        help="От 1 (жёсткие условия) до 5 (скидки, обмен брака, мелкие партии).",
    )
    pmk_preferred_channel = fields.Selection(
        [
            ("mail", "Почта"),
            ("whatsapp", "WhatsApp"),
            ("max", "Max"),
            ("telegram", "Telegram"),
            ("phone", "Телефон"),
        ],
        string="Канал связи",
        default="mail",
        help="Основной канал, куда этому поставщику отправляем заявки на металл.",
    )
    pmk_supplier_rating = fields.Float(
        string="Рейтинг",
        digits=(2, 1),
        compute="_compute_pmk_supplier_rating",
        store=True,
    )
    pmk_supplier_rating_label = fields.Char(
        string="Оценка",
        compute="_compute_pmk_supplier_rating",
        store=True,
    )

    @api.depends(
        "pmk_warehouse_type",
        "pmk_distance_score",
        "pmk_loading_score",
        "pmk_deferral_days",
        "pmk_loyalty_score",
    )
    def _compute_pmk_supplier_rating(self):
        for partner in self:
            scores = []
            if partner.pmk_warehouse_type:
                scores.append(5.0 if partner.pmk_warehouse_type == "closed" else 3.0)
            if partner.pmk_distance_score:
                scores.append(float(partner.pmk_distance_score))
            if partner.pmk_loading_score:
                scores.append(float(partner.pmk_loading_score))
            if partner.pmk_loyalty_score:
                scores.append(float(partner.pmk_loyalty_score))
            if scores or (partner.pmk_deferral_days or 0) > 0:
                days = partner.pmk_deferral_days or 0
                if days >= 14:
                    def_score = 5.0
                elif days >= 7:
                    def_score = 4.0
                elif days > 0:
                    def_score = 3.0
                else:
                    def_score = 1.0
                scores.append(def_score)
            if scores:
                val = round(sum(scores) / len(scores), 1)
                partner.pmk_supplier_rating = val
                partner.pmk_supplier_rating_label = f"★ {val:.1f}"
            else:
                partner.pmk_supplier_rating = 0.0
                partner.pmk_supplier_rating_label = "—"
