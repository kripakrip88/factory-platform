# -*- coding: utf-8 -*-
"""Настраиваемые категории изделий (pmk.product.type, 2026-12-13).

Позволяет любому менеджеру завести новую категорию изделий (например,
«Арматурные каркасы»), выбрать инженерную SVG-иконку, ключевые слова для
автоопределения и калькулятор по умолчанию. При создании автоматически
создаются папки в Номенклатуре: Изделия / <Категория> / (Типовые | Индивидуальные).
"""
import re

from odoo import api, fields, models

ICON_CHOICES = [
    ("rebar", "Арматурный каркас / сетка"),
    ("zk", "Закладная деталь"),
    ("bolt", "Фундаментный болт"),
    ("vent", "Вентиляционный зонт"),
    ("dobor", "Доборный элемент"),
    ("gutter", "Водосточная система"),
    ("ebk", "Безопасность кровли (ЭБК)"),
    ("fence3d", "Забор 3D / ограждение"),
    ("pile", "Винтовая свая"),
    ("plate", "Пластина / лазерная резка"),
    ("kolodec", "Изделие колодцев"),
    ("truss", "Ферма / балка"),
    ("ladder", "Лестница / площадка"),
    ("gate", "Ворота / калитка"),
    ("bracket", "Кронштейн / опора"),
    ("pipe", "Труба / отвод"),
    ("metal", "Металлоконструкция (общее)"),
    ("service", "Услуга (доставка, монтаж)"),
]

CALC_MODES = [
    ("spec", "Калькулятор позиции (Бутик / Конструкции)"),
    ("zk", "Закладные МН (1.400)"),
    ("bolt", "Фундаментные болты (БФ)"),
    ("vent", "Вентзонты"),
    ("dobor", "Доборные элементы"),
    ("gutter", "Водосточная система"),
    ("ebk", "Элементы безопасности кровли (ЭБК)"),
    ("fence3d", "Заборы 3D"),
    ("plate", "Пластины (лазер)"),
    ("kolodec", "Колодцы (ТПР)"),
    ("none", "Без калькулятора"),
]


def _slugify(name):
    trans = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    raw = "".join(trans.get(ch, ch) for ch in (name or "").lower())
    slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return (slug[:32] or "custom")


class PmkProductType(models.Model):
    _name = "pmk.product.type"
    _description = "Категория изделий (производство)"
    _order = "sequence, id"

    name = fields.Char("Название категории", required=True)
    code = fields.Char("Код", required=True, index=True, copy=False)
    icon_key = fields.Selection(ICON_CHOICES, "Иконка", required=True, default="rebar")
    calc_mode = fields.Selection(CALC_MODES, "Калькулятор", required=True, default="spec")
    keywords = fields.Char(
        "Ключевые слова (через запятую)",
        help="Для автоподстановки категории при вводе нового изделия (например: каркас, арматур, сетк).",
    )
    categ_id = fields.Many2one("product.category", "Папка в номенклатуре", ondelete="set null")
    categ_typical_id = fields.Many2one("product.category", "Папка «Типовые»", ondelete="set null")
    categ_custom_id = fields.Many2one("product.category", "Папка «Индивидуальные»", ondelete="set null")
    sequence = fields.Integer("Порядок", default=50)
    active = fields.Boolean("Активна", default=True)

    _sql_constraints = [
        ("code_uniq", "unique(code)", "Категория с таким кодом уже существует."),
    ]

    def _ensure_folders(self):
        """Создать папку Изделия / <Название> / (Типовые | Индивидуальные), если ещё нет."""
        sales_root = self.env.ref("pmk_orders.product_categ_sales_root", raise_if_not_found=False)
        service_cat = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        Categ = self.env["product.category"].sudo()
        for rec in self:
            if rec.code == "service" and service_cat:
                rec.sudo().write({
                    "categ_id": service_cat.id,
                    "categ_typical_id": service_cat.id,
                    "categ_custom_id": service_cat.id,
                })
                continue
            if not sales_root:
                continue
            parent = rec.categ_id
            if not parent:
                parent = Categ.search([("name", "=", rec.name), ("parent_id", "=", sales_root.id)], limit=1)
            if not parent:
                parent = Categ.create({"name": rec.name, "parent_id": sales_root.id})
            typ = rec.categ_typical_id or Categ.search(
                [("name", "=", "Типовые"), ("parent_id", "=", parent.id)], limit=1
            ) or Categ.create({"name": "Типовые", "parent_id": parent.id})
            cus = rec.categ_custom_id or Categ.search(
                [("name", "=", "Индивидуальные"), ("parent_id", "=", parent.id)], limit=1
            ) or Categ.create({"name": "Индивидуальные", "parent_id": parent.id})
            rec.sudo().write({
                "categ_id": parent.id,
                "categ_typical_id": typ.id,
                "categ_custom_id": cus.id,
            })

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("code") and vals.get("name"):
                base = _slugify(vals["name"])
                code = base
                n = 2
                while self.sudo().search_count([("code", "=", code)]):
                    code = f"{base}_{n}"
                    n += 1
                vals["code"] = code
        recs = super().create(vals_list)
        recs._ensure_folders()
        return recs

    @api.model
    def pmk_list_types(self):
        """Список активных категорий для поповера выбора иконки и справочника."""
        recs = self.search([("active", "=", True)], order="sequence, id")
        return [
            {
                "id": r.id,
                "code": r.code,
                "name": r.name,
                "icon_key": r.icon_key or "metal",
                "calc_mode": r.calc_mode or "spec",
            }
            for r in recs
        ]
