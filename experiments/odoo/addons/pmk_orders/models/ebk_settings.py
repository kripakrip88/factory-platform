# -*- coding: utf-8 -*-
"""Датированный справочник нормативов ЭБК — элементов безопасности кровли (2026-12-11).

Хранит:
  • Прайс за 1 комплект по 7 типовым изделиям ЭБК (по паспортам СТО 0141748915-001-2024,
    исполнение профильная труба 20×20×1,5 / 20×20×2) + доплаты за фальц и глухари 8×60;
  • Ссылки на лист 1,5 мм и профильные трубы из справочника металла для расчёта
    «От металла и метизов», цены метизов, порошковой покраски и коэффициент наценки;
  • Нормы расхода листа 1,5 мм (м² на комплект) и число прижимных скоб на опору для фальца.

Поддерживает версионность по датам (date_from / date_to + «Новая версия»).
"""
from odoo import api, fields, models


def _find_sheet_15(env):
    Sheet = env["pmk.metal.sheet"].sudo()
    for sheet_type in ("Гладкий", "Горячекатаный", "Лист г/к"):
        rec = Sheet.search(
            [("sheet_type", "ilike", sheet_type), ("thickness_mm", ">=", 1.45), ("thickness_mm", "<=", 1.55)],
            limit=1,
        )
        if rec:
            return rec
    return Sheet.search([("thickness_mm", ">=", 1.45), ("thickness_mm", "<=", 1.55)], limit=1)


def _find_profile(env, patterns):
    Profile = env["pmk.metal.profile"].sudo()
    for pat in patterns:
        rec = Profile.search([("size_label", "ilike", pat)], limit=1)
        if rec:
            return rec
        rec = Profile.search([("display_name", "ilike", pat)], limit=1)
        if rec:
            return rec
    return Profile


class EbkSettings(models.Model):
    _name = "pmk.ebk.settings"
    _inherit = ["pmk.dated.normative.mixin"]
    _description = "Нормативы ЭБК (элементы безопасности кровли)"
    _normative_title_prefix = "Нормативы ЭБК"

    # ── 1. Прайс за 1 комплект (режим «По прайсу», профлист/МЧ, без глухарей) ─
    price_vostok_600 = fields.Float("ВОСТОК-600 (ограждение 600×3000), ₽", digits=(12, 2), default=0.0)
    price_vostok_600_sng = fields.Float("ВОСТОК-600 СнГ (600×3000 со СнГ), ₽", digits=(12, 2), default=0.0)
    price_vostok_1200_sng = fields.Float("ВОСТОК-1200 СнГ (1200×3000 со СнГ), ₽", digits=(12, 2), default=0.0)
    price_snezhok = fields.Float("СНЕЖОК-3000 (снегозадержатель 3 м), ₽", digits=(12, 2), default=0.0)
    price_pm_1250 = fields.Float("ПМ-1250 (переходной мостик 400×1250), ₽", digits=(12, 2), default=0.0)
    price_pm_1200_og = fields.Float("ПМ-1200 с ограждением (400×1200), ₽", digits=(12, 2), default=0.0)
    price_kl_1860 = fields.Float("КЛ-1860 (кровельная лестница 455×1860), ₽", digits=(12, 2), default=0.0)

    price_falts_per_support = fields.Float(
        "Доплата за фальц (на 1 опору/крепление), ₽", digits=(12, 2), default=0.0,
        help="Прибавляется в режиме «По прайсу» за каждую опору (3 на ограждение/СнГ, 2 на ПМ, 4 на КЛ).",
    )
    price_glukhar_unit = fields.Float(
        "Доплата за глухарь 8×60 (в прайсе), ₽/шт", digits=(12, 2), default=25.0,
        help="Прибавляется в режиме «По прайсу», если включена галочка «Крепёж к кровле (глухари 8×60)».",
    )

    # ── 2. Материалы, покраска и метизы (режим «От металла и метизов») ──────
    sheet_15_id = fields.Many2one(
        "pmk.metal.sheet", "Лист г/к 1,5 мм",
        help="Лист 1,5 мм для опор, планок, стоек и трапов. Если пусто или нет цены — берётся резервная цена за кг.",
    )
    pipe_20x20_15_id = fields.Many2one("pmk.metal.profile", "Труба 20×20×1,5")
    pipe_20x20_2_id = fields.Many2one("pmk.metal.profile", "Труба 20×20×2 (ВОСТОК-1200)")
    pipe_15x15_15_id = fields.Many2one("pmk.metal.profile", "Труба 15×15×1,5 (вставки)")
    pipe_40x20_2_id = fields.Many2one("pmk.metal.profile", "Труба 40×20×2 (тетива КЛ)")
    pipe_vgp_20_id = fields.Many2one("pmk.metal.profile", "Труба ВГП 20×2,5 (ступени КЛ)")

    fallback_metal_price_kg = fields.Float(
        "Резервная цена металла, ₽/кг", digits=(12, 2), default=95.0,
        help="Используется, если в справочнике металла не найдена цена поставщика для профиля или листа.",
    )
    paint_price_kg = fields.Float(
        "Порошковая покраска + антикор, ₽/кг", digits=(12, 2), default=55.0,
        help="Стоимость антикоррозийного грунта и порошковой окраски RAL в пересчёте на 1 кг изделия.",
    )
    metal_coef = fields.Float(
        "Коэф. наценки (по умолчанию)", digits=(6, 2), default=1.80,
        help="Множитель на себестоимость (металл + покраска + метизы) в режиме «От металла и метизов».",
    )

    # Цены метизов и комплектующих (себестоимость, ₽/шт)
    cost_bolt_m6x16_set = fields.Float("Болт М6×16 + гайка + 2 шайбы, ₽/компл", digits=(12, 2), default=6.0)
    cost_bolt_m8x40_set = fields.Float("Болт М8×40 + гайка + 2 шайбы, ₽/компл", digits=(12, 2), default=14.0)
    cost_screw_48x16 = fields.Float("Саморез кровельный 4,8×16, ₽/шт", digits=(12, 2), default=3.5)
    cost_screw_42x16 = fields.Float("Саморез прессшайба 4,2×16, ₽/шт", digits=(12, 2), default=2.0)
    cost_epdm_4 = fields.Float("Прокладка EPDM 30×30×4, ₽/шт", digits=(12, 2), default=15.0)
    cost_epdm_10 = fields.Float("Прокладка EPDM 30×30×10, ₽/шт", digits=(12, 2), default=25.0)
    cost_glukhar_8x60 = fields.Float("Шуруп-глухарь 8×60, ₽/шт", digits=(12, 2), default=18.0)
    cost_falts_clamp_set = fields.Float(
        "Скоба фальц + болт М6×40 + гайка + 2 шайбы, ₽/шт", digits=(12, 2), default=85.0,
    )

    # ── 3. Нормы расхода листа 1,5 мм и креплений ───────────────────────────
    sheet_sqm_vostok_600 = fields.Float("Лист 1,5 мм на ВОСТОК-600 / 600 СнГ, м²", digits=(8, 3), default=0.320)
    sheet_sqm_vostok_1200 = fields.Float("Лист 1,5 мм на ВОСТОК-1200 СнГ, м²", digits=(8, 3), default=0.520)
    sheet_sqm_snezhok = fields.Float("Лист 1,5 мм на СНЕЖОК-3000, м²", digits=(8, 3), default=0.160)
    sheet_sqm_pm_1250 = fields.Float("Лист 1,5 мм на ПМ-1250, м²", digits=(8, 3), default=0.820)
    sheet_sqm_pm_1200_og = fields.Float("Лист 1,5 мм на ПМ-1200 с огр., м²", digits=(8, 3), default=1.020)
    sheet_sqm_kl_1860 = fields.Float("Лист 1,5 мм на КЛ-1860 (4 крепл.), м²", digits=(8, 3), default=0.120)
    falts_clamps_per_support = fields.Integer(
        "Скоб фальца на 1 опору/крепление", default=4,
        help="По паспорту на ВОСТОК-600 (3 опоры) идёт 12 прижимных скоб = 4 скобы на опору.",
    )

    @api.model
    def _default_initial_vals(self):
        vals = super()._default_initial_vals()
        vals.update({
            "sheet_15_id": _find_sheet_15(self.env).id or False,
            "pipe_20x20_15_id": _find_profile(self.env, ("20х20х1,5", "20x20x1.5", "20х20х1.5")).id or False,
            "pipe_20x20_2_id": _find_profile(self.env, ("20х20х2", "20x20x2")).id or False,
            "pipe_15x15_15_id": _find_profile(self.env, ("15х15х1,5", "15x15x1.5", "15х15х1.5")).id or False,
            "pipe_40x20_2_id": _find_profile(self.env, ("40х20х2", "40x20x2")).id or False,
            "pipe_vgp_20_id": _find_profile(self.env, ("20х2,5", "20x2.5", "Ду 20", "ВГП 20")).id or False,
            "note": "Создано автоматически по паспортам СТО 0141748915-001-2024 "
                    "(исполнение: профильная труба 20×20×1,5 / 20×20×2).",
        })
        return vals
