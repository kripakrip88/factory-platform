# -*- coding: utf-8 -*-
"""Инженерные характеристики металла, метизов и ЛКП в карточке «Номенклатуры».

Единый справочник (2026-12-11): вместо дублирования в отдельных меню
«Линейный прокат / Лист / Метизы / Краски» все инженерные поля (ГОСТ,
типоразмер, вес метра/м²/штуки, площадь окраски, толщина, класс прочности,
расход краски) отображаются и редактируются прямо в карточке Номенклатуры
(product.template) на вкладке «Характеристики».

Данные НЕ дублируются: поля связаны с pmk.metal.profile / pmk.metal.sheet /
pmk.metal.fastener / pmk.paint.coating напрямую (related, readonly=False),
поэтому правка в Номенклатуре мгновенно попадает в калькуляторы и расчёты.
"""
from odoo import api, fields, models


class ProductTemplateSpecs(models.Model):
    _inherit = "product.template"

    pmk_profile_id = fields.Many2one(
        "pmk.metal.profile", "Запись проката",
        compute="_compute_pmk_spec_links",
        search="_search_pmk_profile_id",
    )
    pmk_sheet_id = fields.Many2one(
        "pmk.metal.sheet", "Запись листа",
        compute="_compute_pmk_spec_links",
        search="_search_pmk_sheet_id",
    )
    pmk_fastener_id = fields.Many2one(
        "pmk.metal.fastener", "Запись метиза",
        compute="_compute_pmk_spec_links",
        search="_search_pmk_fastener_id",
    )
    pmk_paint_id = fields.Many2one(
        "pmk.paint.coating", "Запись ЛКП",
        compute="_compute_pmk_spec_links",
        search="_search_pmk_paint_id",
    )
    pmk_spec_kind = fields.Selection(
        [
            ("none", "Обычная позиция"),
            ("profile", "Линейный прокат"),
            ("sheet", "Листовой прокат"),
            ("fastener", "Метиз"),
            ("paint", "Лакокрасочное покрытие"),
        ],
        string="Инженерный тип",
        compute="_compute_pmk_spec_links",
    )

    # ── Линейный прокат (pmk.metal.profile) ─────────────────────────────
    pmk_prof_type_id = fields.Many2one(
        related="pmk_profile_id.type_id", string="Вид проката", readonly=False,
    )
    pmk_prof_size_label = fields.Char(
        related="pmk_profile_id.size_label", string="Типоразмер", readonly=False,
    )
    pmk_prof_gost = fields.Char(
        related="pmk_profile_id.gost", string="Стандарт (ГОСТ)", readonly=False,
    )
    pmk_prof_mass_per_meter = fields.Float(
        related="pmk_profile_id.mass_per_meter", string="Масса, кг/м", readonly=False,
    )
    pmk_prof_surface_per_meter = fields.Float(
        related="pmk_profile_id.surface_per_meter", string="Площадь окраски, м²/м", readonly=False,
    )
    pmk_prof_du = fields.Integer(
        related="pmk_profile_id.du", string="Ду, мм", readonly=False,
    )
    pmk_prof_outer_mm = fields.Float(
        related="pmk_profile_id.outer_mm", string="Наружный Ø, мм", readonly=False,
    )
    pmk_prof_wall_mm = fields.Float(
        related="pmk_profile_id.wall_mm", string="Толщина стенки, мм", readonly=False,
    )

    # ── Листовой прокат (pmk.metal.sheet) ───────────────────────────────
    pmk_sheet_type = fields.Char(
        related="pmk_sheet_id.sheet_type", string="Вид листа", readonly=False,
    )
    pmk_sheet_thickness_mm = fields.Float(
        related="pmk_sheet_id.thickness_mm", string="Толщина, мм", readonly=False,
    )
    pmk_sheet_size_label = fields.Char(
        related="pmk_sheet_id.size_label", string="Размер", readonly=False,
    )
    pmk_sheet_gost = fields.Char(
        related="pmk_sheet_id.gost", string="Стандарт (ГОСТ)", readonly=False,
    )
    pmk_sheet_mass_per_sqm = fields.Float(
        related="pmk_sheet_id.mass_per_sqm", string="Масса, кг/м²", readonly=False,
    )

    # ── Метизы (pmk.metal.fastener) ─────────────────────────────────────
    pmk_fast_type = fields.Selection(
        related="pmk_fastener_id.fastener_type", string="Вид метиза", readonly=False,
    )
    pmk_fast_size_label = fields.Char(
        related="pmk_fastener_id.size_label", string="Типоразмер", readonly=False,
    )
    pmk_fast_gost = fields.Char(
        related="pmk_fastener_id.gost", string="Стандарт (ГОСТ / DIN)", readonly=False,
    )
    pmk_fast_weight_kg = fields.Float(
        related="pmk_fastener_id.weight_kg", string="Масса, кг/шт", readonly=False,
    )
    pmk_fast_strength_class = fields.Char(
        related="pmk_fastener_id.strength_class", string="Класс прочности", readonly=False,
    )
    pmk_fast_coating = fields.Selection(
        related="pmk_fastener_id.coating", string="Покрытие", readonly=False,
    )
    pmk_fast_full_thread = fields.Boolean(
        related="pmk_fastener_id.full_thread", string="Полная резьба", readonly=False,
    )

    # ── Лакокрасочные покрытия (pmk.paint.coating) ──────────────────────
    pmk_paint_type = fields.Selection(
        related="pmk_paint_id.paint_type", string="Вид ЛКП", readonly=False,
    )
    pmk_paint_color = fields.Char(
        related="pmk_paint_id.color", string="Цвет / RAL", readonly=False,
    )
    pmk_paint_consumption = fields.Float(
        related="pmk_paint_id.consumption", string="Расход, кг/м²", readonly=False,
    )
    pmk_paint_base_thickness_um = fields.Float(
        related="pmk_paint_id.base_thickness_um", string="Базовая толщина, мкм", readonly=False,
    )
    pmk_paint_layers = fields.Integer(
        related="pmk_paint_id.layers", string="Слоёв", readonly=False,
    )

    def _search_spec_link(self, model_name, operator, value):
        recs = self.env[model_name].sudo().with_context(active_test=False).search(
            [("id", operator, value)]
        )
        return [("id", "in", recs.mapped("product_tmpl_id").ids)]

    def _search_pmk_profile_id(self, operator, value):
        return self._search_spec_link("pmk.metal.profile", operator, value)

    def _search_pmk_sheet_id(self, operator, value):
        return self._search_spec_link("pmk.metal.sheet", operator, value)

    def _search_pmk_fastener_id(self, operator, value):
        return self._search_spec_link("pmk.metal.fastener", operator, value)

    def _search_pmk_paint_id(self, operator, value):
        return self._search_spec_link("pmk.paint.coating", operator, value)

    @api.depends("name")
    def _compute_pmk_spec_links(self):
        ids = [tmpl._origin.id for tmpl in self if tmpl._origin.id]
        by_model = {
            "profile": {},
            "sheet": {},
            "fastener": {},
            "paint": {},
        }
        if ids:
            mapping = (
                ("profile", "pmk.metal.profile"),
                ("sheet", "pmk.metal.sheet"),
                ("fastener", "pmk.metal.fastener"),
                ("paint", "pmk.paint.coating"),
            )
            for key, model in mapping:
                recs = self.env[model].sudo().with_context(active_test=False).search(
                    [("product_tmpl_id", "in", ids)]
                )
                for rec in recs:
                    by_model[key][rec.product_tmpl_id.id] = rec

        for tmpl in self:
            tid = tmpl._origin.id
            prof = by_model["profile"].get(tid, False)
            sheet = by_model["sheet"].get(tid, False)
            fast = by_model["fastener"].get(tid, False)
            paint = by_model["paint"].get(tid, False)
            tmpl.pmk_profile_id = prof
            tmpl.pmk_sheet_id = sheet
            tmpl.pmk_fastener_id = fast
            tmpl.pmk_paint_id = paint
            if prof:
                tmpl.pmk_spec_kind = "profile"
            elif sheet:
                tmpl.pmk_spec_kind = "sheet"
            elif fast:
                tmpl.pmk_spec_kind = "fastener"
            elif paint:
                tmpl.pmk_spec_kind = "paint"
            else:
                tmpl.pmk_spec_kind = "none"
