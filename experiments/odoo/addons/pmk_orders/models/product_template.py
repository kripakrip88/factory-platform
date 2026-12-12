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
from odoo import Command, api, fields, models

SALES_QUICK_CREATE = "pmk_sales_quick_create"


def _apply_sales_quick_defaults(env, vals):
    """Проставить безопасные значения для новой продажной номенклатуры."""
    vals.setdefault("type", "service")
    vals.setdefault("sale_ok", True)
    vals.setdefault("purchase_ok", False)
    vals.setdefault("invoice_policy", "order")
    vals.setdefault("taxes_id", [Command.clear()])
    vals.setdefault("supplier_taxes_id", [Command.clear()])
    if not vals.get("categ_id"):
        categ = env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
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

    @api.depends("sale_ok", "purchase_ok", "categ_id", "categ_id.parent_path")
    def _compute_pmk_in_sales_catalog(self):
        sales_root = self.env.ref("pmk_orders.product_categ_sales_root", raise_if_not_found=False)
        mk_service = self.env.ref("pmk_orders.product_mk_service", raise_if_not_found=False)
        root_id = sales_root.id if sales_root else None
        mk_id = mk_service.id if mk_service else None
        for tmpl in self:
            if not tmpl.sale_ok or (mk_id and tmpl.id == mk_id):
                tmpl.pmk_in_sales_catalog = False
                continue
            in_sales_branch = False
            if root_id and tmpl.categ_id:
                if tmpl.categ_id.id == root_id:
                    in_sales_branch = True
                elif tmpl.categ_id.parent_path:
                    path = f"/{tmpl.categ_id.parent_path}"
                    in_sales_branch = f"/{root_id}/" in path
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
