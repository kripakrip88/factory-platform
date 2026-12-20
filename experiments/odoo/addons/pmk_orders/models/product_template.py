# -*- coding: utf-8 -*-
"""Чистый каталог продаж в счёте покупателю (pmk_orders).

Сырьё (2 400+ позиций металлопроката, листов, метизов, ЛКП) в счёте
покупателю мешает менеджеру: при выборе позиции в строке счёта нужны
только продаваемые изделия и услуги («Типовые изделия», «Индивидуальные
изделия», «Услуги»).

При быстром создании новой позиции прямо из строки счёта (контекст
pmk_sales_quick_create=True) карточка автоматически получает безопасные
настройки:
  • категория «Индивидуальные изделия»;
  • type='service', invoice_policy='order', purchase_ok=False — при
    подтверждении счёта не плодятся складские отгрузки, закупки и задачи;
  • taxes_id очищен — налог ставит режим нашей организации (pmk_org).
"""
import re

from odoo import Command, api, fields, models

SALES_QUICK_CREATE = "pmk_sales_quick_create"

PMK_PROD_TYPES = [
    ("bolt", "Фундаментные болты"),
    ("zk", "Закладные детали"),
    ("rebar", "Арматурные каркасы"),
    ("dobor", "Доборные элементы"),
    ("vent", "Вентиляционные зонты"),
    ("ebk", "Элементы безопасности кровли (ЭБК)"),
    ("gutter", "Водосточные системы"),
    ("fence3d", "Заборы 3D и ограждения"),
    ("pile", "Винтовые сваи"),
    ("plate", "Пластины и лазерная резка"),
    ("kolodec", "Металлоизделия для колодцев"),
    ("metal", "Металлоконструкции (общее)"),
    ("service", "Услуги (доставка, монтаж)"),
    ("other", "Прочее"),
]

_PROD_TYPE_RULES = (
    ("rebar", re.compile(r"арматур|каркас\w*\s+(?:арм|кр|пк)|сетк\w*\s+арм", re.I)),
    ("pile", re.compile(r"сва[яийюе]|свс\b|оголовк", re.I)),
    ("bolt", re.compile(r"болт|шпильк|анкер", re.I)),
    ("zk", re.compile(r"закладн|\bмн[\s\-]?\d|\bзд[\s\-]?\d", re.I)),
    ("vent", re.compile(r"зонт|вытяж|вент", re.I)),
    ("ebk", re.compile(r"снегозадерж|эбк\b|огражден\w*\s+кров|переходн\w*\s+мостик|кровельн\w*\s+лестниц", re.I)),
    ("gutter", re.compile(r"водосто|ж[её]лоб|воронк|водоотвод", re.I)),
    ("dobor", re.compile(r"добор|отлив|кон[её]к|парапет|ендов|примыкан|ветров\w*\s+планк|капельник|нащельник|фасонн", re.I)),
    ("fence3d", re.compile(r"забор|3[\s\-]?[dд]\b|секци\w*\s+огражд|калитк|ворот", re.I)),
    ("plate", re.compile(r"пластин|косынк|фланец|фланц|фасонк|лазер", re.I)),
    ("kolodec", re.compile(r"колод|скоб\w*\s+ходо|люк\b", re.I)),
    ("service", re.compile(r"доставк|монтаж|разгрузк|погрузк|покраск|полимер|резк|гибк|услуг", re.I)),
)


def _guess_prod_type(name):
    """Определить производственный тип изделия по названию (можно поправить руками)."""
    text = (name or "").strip()
    if not text:
        return False
    for code, pattern in _PROD_TYPE_RULES:
        if pattern.search(text):
            return code
    return "metal"


def _resolve_customer_id(env):
    pid = env.context.get("partner_id")
    if not pid:
        return False
    partner = env["res.partner"].browse(int(pid)).exists()
    if not partner:
        return False
    return (partner.commercial_partner_id or partner).id


_TYPE_TO_CATEG_KEY = {
    "zk": "zk",
    "bolt": "bolt",
    "ebk": "ebk",
    "dobor": "dobor",
    "vent": "vent",
    "gutter": "gutter",
    "fence3d": "fence3d",
    "pile": "pile",
    "plate": "plate",
    "kolodec": "kolodec",
    "metal": "metal",
    "other": "metal",
}


def _resolve_sales_category(env, prod_type, is_custom=False):
    """Подобрать папку в дереве «Изделия и услуги / <Тип> / (Типовые | Индивидуальные)»."""
    if prod_type == "service":
        return env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
    key = _TYPE_TO_CATEG_KEY.get(prod_type or "metal", "metal")
    suffix = "custom" if is_custom else "typical"
    cat = env.ref(f"pmk_orders.product_categ_type_{key}_{suffix}", raise_if_not_found=False)
    if cat:
        return cat
    fallback = "pmk_orders.product_categ_custom" if is_custom else "pmk_orders.product_categ_typical"
    return env.ref(fallback, raise_if_not_found=False)


def _is_custom_category(env, categ):
    if not categ:
        return False
    legacy_custom = env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
    if legacy_custom and categ.id == legacy_custom.id:
        return True
    return (categ.name or "").strip().lower() == "индивидуальные"


def _apply_sales_quick_defaults(env, vals):
    """Проставить безопасные значения для новой продажной номенклатуры."""
    vals.setdefault("type", "service")
    vals.setdefault("sale_ok", True)
    vals.setdefault("purchase_ok", False)
    vals.setdefault("invoice_policy", "order")
    vals.setdefault("taxes_id", [Command.clear()])
    vals.setdefault("supplier_taxes_id", [Command.clear()])
    if not vals.get("pmk_customer_id"):
        cid = _resolve_customer_id(env)
        if cid:
            vals["pmk_customer_id"] = cid
    if not vals.get("pmk_prod_type") and vals.get("name"):
        guessed = _guess_prod_type(vals["name"])
        if guessed:
            vals["pmk_prod_type"] = guessed
    if not vals.get("categ_id"):
        categ = _resolve_sales_category(env, vals.get("pmk_prod_type"), is_custom=True)
        if categ:
            vals["categ_id"] = categ.id
    return vals


class ProductTemplate(models.Model):
    _inherit = "product.template"

    # В сгруппированном списке «Номенклатуры» сумма цен разных позиций бессмысленна.
    list_price = fields.Float(aggregator=None)

    pmk_in_sales_catalog = fields.Boolean(
        "В каталоге продаж",
        compute="_compute_pmk_in_sales_catalog",
        store=True,
        index=True,
        help="Показывать позицию при выборе номенклатуры в счёте покупателю "
             "(без сырья: металлопроката, листов и метизов).",
    )
    pmk_customer_id = fields.Many2one(
        "res.partner",
        "Заказчик",
        index=True,
        help="Для индивидуальных изделий — контрагент, под которого изготавливалась позиция. "
             "При создании из счёта подставляется автоматически.",
    )
    pmk_doc_ref = fields.Char(
        "№ РД / чертежа",
        index=True,
        help="Номер рабочей документации, чертежа или спецификации для быстрого поиска.",
    )
    pmk_prod_type = fields.Selection(
        PMK_PROD_TYPES,
        "Тип изделия (производство)",
        index=True,
        help="Производственная категория изделия (болты, закладные, доборка, ЭБК, сваи…) — "
             "для группировки и последующей привязки этапов производства.",
    )
    pmk_type_id = fields.Many2one(
        "pmk.product.type",
        "Категория изделий (справочник)",
        index=True,
        ondelete="set null",
        help="Настраиваемая категория изделий с собственной иконкой и папкой в номенклатуре.",
    )

    @api.depends("sale_ok", "purchase_ok", "categ_id", "categ_id.parent_path")
    def _compute_pmk_in_sales_catalog(self):
        sales_root = self.env.ref("pmk_orders.product_categ_sales_root", raise_if_not_found=False)
        service_cat = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        mk_service = self.env.ref("pmk_orders.product_mk_service", raise_if_not_found=False)
        root_ids = {r.id for r in (sales_root, service_cat) if r}
        mk_id = mk_service.id if mk_service else None
        for tmpl in self:
            if not tmpl.sale_ok or (mk_id and tmpl.id == mk_id):
                tmpl.pmk_in_sales_catalog = False
                continue
            in_sales_branch = False
            if root_ids and tmpl.categ_id:
                if tmpl.categ_id.id in root_ids:
                    in_sales_branch = True
                elif tmpl.categ_id.parent_path:
                    path = f"/{tmpl.categ_id.parent_path}"
                    in_sales_branch = any(f"/{rid}/" in path for rid in root_ids)
            tmpl.pmk_in_sales_catalog = bool(in_sales_branch or not tmpl.purchase_ok)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if self.env.context.get(SALES_QUICK_CREATE):
            defaults = _apply_sales_quick_defaults(self.env, {})
            for key, val in defaults.items():
                if key in fields_list:
                    res[key] = val
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(SALES_QUICK_CREATE):
            vals_list = [_apply_sales_quick_defaults(self.env, dict(vals)) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if (
            ("pmk_prod_type" in vals or "pmk_customer_id" in vals)
            and "categ_id" not in vals
            and not self.env.context.get("pmk_skip_categ_sync")
        ):
            for tmpl in self:
                if not tmpl.pmk_in_sales_catalog:
                    continue
                ptype = tmpl.pmk_prod_type or _guess_prod_type(tmpl.name)
                if not ptype:
                    continue
                is_custom = bool(tmpl.pmk_customer_id) or _is_custom_category(self.env, tmpl.categ_id)
                target = _resolve_sales_category(self.env, ptype, is_custom=is_custom)
                if target and tmpl.categ_id.id != target.id:
                    tmpl.with_context(pmk_skip_categ_sync=True).write({"categ_id": target.id})
        return res

    @api.model
    def pmk_sync_catalog_categories(self):
        """Разложить существующие позиции каталога продаж по папкам
        «Изделия и услуги / <Тип> / (Типовые | Индивидуальные)»."""
        typical_xids = {
            "pmk_orders.product_vent_typical": "vent",
            "pmk_orders.product_dobor_typical": "dobor",
            "pmk_orders.product_plate_typical": "plate",
            "pmk_orders.product_fence_typical": "fence3d",
            "pmk_orders.product_ebk_typical": "ebk",
            "pmk_orders.product_gutter_typical": "gutter",
            "pmk_bolt.product_bolt_typical": "bolt",
            "pmk_zakladnye.product_zk_typical": "zk",
            "pmk_kolodec.product_kolodec_typical": "kolodec",
        }
        handled_ids = set()
        for xid, ptype in typical_xids.items():
            rec = self.env.ref(xid, raise_if_not_found=False)
            if rec:
                target = _resolve_sales_category(self.env, ptype, is_custom=False)
                vals = {"pmk_prod_type": ptype}
                if target:
                    vals["categ_id"] = target.id
                rec.sudo().with_context(pmk_skip_categ_sync=True).write(vals)
                handled_ids.add(rec.id)

        legacy_custom = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
        legacy_typical = self.env.ref("pmk_orders.product_categ_typical", raise_if_not_found=False)
        cats = [c.id for c in (legacy_custom, legacy_typical) if c]
        if cats:
            for tmpl in self.sudo().search([("categ_id", "in", cats), ("id", "not in", list(handled_ids))]):
                ptype = tmpl.pmk_prod_type or _guess_prod_type(tmpl.name) or "metal"
                is_custom = bool(tmpl.pmk_customer_id) or (legacy_custom and tmpl.categ_id.id == legacy_custom.id)
                target = _resolve_sales_category(self.env, ptype, is_custom=is_custom)
                vals = {"pmk_prod_type": ptype}
                if target:
                    vals["categ_id"] = target.id
                tmpl.with_context(pmk_skip_categ_sync=True).write(vals)
        return True


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if self.env.context.get(SALES_QUICK_CREATE):
            defaults = _apply_sales_quick_defaults(self.env, {})
            for key, val in defaults.items():
                if key in fields_list:
                    res[key] = val
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(SALES_QUICK_CREATE):
            vals_list = [_apply_sales_quick_defaults(self.env, dict(vals)) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if (
            ("pmk_prod_type" in vals or "pmk_customer_id" in vals)
            and "categ_id" not in vals
            and not self.env.context.get("pmk_skip_categ_sync")
        ):
            for tmpl in self:
                if not tmpl.pmk_in_sales_catalog:
                    continue
                ptype = tmpl.pmk_prod_type or _guess_prod_type(tmpl.name)
                if not ptype:
                    continue
                is_custom = bool(tmpl.pmk_customer_id) or _is_custom_category(self.env, tmpl.categ_id)
                target = _resolve_sales_category(self.env, ptype, is_custom=is_custom)
                if target and tmpl.categ_id.id != target.id:
                    tmpl.with_context(pmk_skip_categ_sync=True).write({"categ_id": target.id})
        return res

    @api.model
    def pmk_sync_catalog_categories(self):
        """Разложить существующие позиции каталога продаж по папкам
        «Изделия и услуги / <Тип> / (Типовые | Индивидуальные)»."""
        typical_xids = {
            "pmk_orders.product_vent_typical": "vent",
            "pmk_orders.product_dobor_typical": "dobor",
            "pmk_orders.product_plate_typical": "plate",
            "pmk_orders.product_fence_typical": "fence3d",
            "pmk_orders.product_ebk_typical": "ebk",
            "pmk_orders.product_gutter_typical": "gutter",
            "pmk_bolt.product_bolt_typical": "bolt",
            "pmk_zakladnye.product_zk_typical": "zk",
            "pmk_kolodec.product_kolodec_typical": "kolodec",
        }
        handled_ids = set()
        for xid, ptype in typical_xids.items():
            rec = self.env.ref(xid, raise_if_not_found=False)
            if rec:
                target = _resolve_sales_category(self.env, ptype, is_custom=False)
                vals = {"pmk_prod_type": ptype}
                if target:
                    vals["categ_id"] = target.id
                rec.sudo().with_context(pmk_skip_categ_sync=True).write(vals)
                handled_ids.add(rec.id)

        legacy_custom = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
        legacy_typical = self.env.ref("pmk_orders.product_categ_typical", raise_if_not_found=False)
        cats = [c.id for c in (legacy_custom, legacy_typical) if c]
        if cats:
            for tmpl in self.sudo().search([("categ_id", "in", cats), ("id", "not in", list(handled_ids))]):
                ptype = tmpl.pmk_prod_type or _guess_prod_type(tmpl.name) or "metal"
                is_custom = bool(tmpl.pmk_customer_id) or (legacy_custom and tmpl.categ_id.id == legacy_custom.id)
                target = _resolve_sales_category(self.env, ptype, is_custom=is_custom)
                vals = {"pmk_prod_type": ptype}
                if target:
                    vals["categ_id"] = target.id
                tmpl.with_context(pmk_skip_categ_sync=True).write(vals)
        return True
