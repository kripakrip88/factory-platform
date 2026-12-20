# -*- coding: utf-8 -*-
"""Быстрый подбор металлоизделий колодцев (ТПР 901-09-11.84 и 902-09-22.84) прямо из счёта (2026-12-11).

Два режима в одном окне:
  • «Каталог ТПР» (по умолчанию) — все 53 марки по альбомам с поиском, фильтром по группам,
    вводом количества 2-м столбцом, живым расчётом себестоимости металла и автоценой по наценке;
  • «Одно изделие (подробно)» — быстрый ввод («с1-04 10шт», «стремянка нр 1800», «мс-5 50шт», «мн1»),
    состав деталей, масса по деталям/альбому, себестоимость, наценка %, история продаж.
"""
import json
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_bridge.tools import spec_text

from ..tools import catalog, parse as kolodec_parse

STEELS = [(s, s) for s in catalog.STEELS]
TYPES = [(k, "%s — %s" % (v["label"], v["album"])) for k, v in catalog.TYPES.items()]
PRICE_GRADE = {"09Г2С": "09Г2С"}


def _ceil_rub(val):
    return float(int(val) + (1 if val > int(val) else 0)) if val > 0 else 0.0


def _kolodec_cost_and_parts(env, kind, mark, steel, day, price_cache=None):
    """Расчёт себестоимости металла и предупреждений для одного изделия колодца.
    → (mass_kg, album_mass, metal_cost, missing_names, parts_lines_text)."""
    if not (kind and mark) or catalog.check(kind, mark):
        return 0.0, 0.0, 0.0, [], ""
    price_cache = price_cache if price_cache is not None else {}
    diameter = catalog.BENT_ROUND.get(kind)
    bend_k = env["pmk.kolodec.bend"]._pmk_factor(diameter) if diameter else None
    parts = catalog.parts(kind, mark, bend_k)
    grade = PRICE_GRADE.get(steel)
    Profile = env["pmk.metal.profile"]
    Sheet = env["pmk.metal.sheet"]

    def _price_ton(material):
        key = (tuple(material), grade or "")
        if key not in price_cache:
            if material[0] == "profile":
                rec = Profile.search(
                    [("profile_type", "=", material[1]), ("size_label", "=", material[2])], limit=1
                )
            else:
                rec = Sheet.search(
                    [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", material[1])], limit=1
                )
            tmpl = rec.product_tmpl_id if rec else False
            seller = tmpl._pmk_find_seller(day, grade=grade) if tmpl else False
            price_cache[key] = (
                spec_text.per_ton(seller.price_discounted, rec._pmk_mass_per_unit(tmpl))
                if seller
                else 0.0
            )
        return price_cache[key]

    total_mass = 0.0
    total_cost = 0.0
    missing = []
    lines_txt = []
    for p in parts:
        m = float(p["qty"]) * float(p["unit_mass"])
        total_mass += m
        if p["metal"]:
            picked_price = 0.0
            for mat in p["material"]:
                pr = _price_ton(mat)
                if pr:
                    picked_price = pr
                    break
            if picked_price:
                c = m * picked_price / 1000.0
                total_cost += c
                lines_txt.append("%s — %g шт × %.3f кг (%.0f ₽)" % (p["name"], p["qty"], p["unit_mass"], c))
            else:
                missing.append(p["name"])
                lines_txt.append("%s — %g шт × %.3f кг (нет цены)" % (p["name"], p["qty"], p["unit_mass"]))
        else:
            missing.append(p["name"] + " (покупное)")
            lines_txt.append("%s — %g шт (покупное)" % (p["name"], p["qty"]))

    return (
        round(total_mass, 2),
        catalog.album_mass(kind, mark),
        round(total_cost, 2),
        missing,
        "\n".join(lines_txt).replace(".", ","),
    )


class KolodecInvoiceWizard(models.TransientModel):
    _name = "pmk.kolodec.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("markup_pct",)
    _description = "Подбор металлоизделий колодцев (ТПР) в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")

    mode = fields.Selection(
        [("catalog", "Каталог ТПР"), ("single", "Одно изделие (подробно)")],
        string="Режим ввода", required=True, default="catalog",
    )

    steel = fields.Selection(STEELS, "Сталь", required=True, default="Ст3пс")
    markup_pct = fields.Float(
        "Наценка, %", digits=(6, 1),
        default=lambda self: self._default_markup(),
        help="Из ценовой политики «Металлоизделия колодцев»; можно поправить для этого подбора.",
    )

    # ── Режим «Каталог ТПР» (OWL-виджет pmk_kolodec_catalog_picker) ──────
    catalog_json = fields.Text("Выбранные из каталога (JSON)", default="[]")

    # ── Режим «Одно изделие (подробно)» ──────────────────────────────────
    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «с1-04 10шт», «стремянка нр 1800», «мс-5 50шт», «мн1», «проставка ду300», «зо», «к1».",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)
    item_type = fields.Selection(TYPES, "Изделие", default="st902")
    mark = fields.Char("Марка", default="С1-04")
    qty = fields.Integer("Количество, шт", default=1)
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_single_price", store=True, readonly=False,
    )

    name = fields.Char("Наименование в счёт", compute="_compute_single_preview")
    mass_one = fields.Float("Масса по деталям, кг", digits=(10, 2), compute="_compute_single_preview")
    album_mass = fields.Float("Масса по альбому, кг", digits=(10, 2), compute="_compute_single_preview")
    mass_total = fields.Float("Масса всего, кг", digits=(10, 1), compute="_compute_single_total")
    cost_one = fields.Float("Металл (себест.), ₽", digits=(12, 2), compute="_compute_single_preview")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_single_total")
    parts_preview = fields.Text("Состав деталей", compute="_compute_single_preview")
    warning = fields.Char("Внимание", compute="_compute_single_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_single_history")

    def _order_day(self):
        order_id = self.env.context.get("default_order_id")
        order = self.order_id or (self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"])
        return (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )

    def _default_markup(self):
        return self.env["pmk.price.policy"]._pmk_markup("kolodec", self._order_day()) or 45.0

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        vals, _notes, err = kolodec_parse.parse(self.quick_text)
        if err:
            self.parse_error = err
            return
        self.parse_error = False
        for key in ("item_type", "mark", "steel", "qty"):
            if vals.get(key):
                setattr(self, key, vals[key])

    @api.depends("item_type", "mark", "steel")
    def _compute_single_preview(self):
        for w in self:
            w.name = ""
            w.mass_one = 0.0
            w.album_mass = 0.0
            w.cost_one = 0.0
            w.parts_preview = ""
            w.warning = ""
            if not (w.item_type and w.mark):
                continue
            err = catalog.check(w.item_type, w.mark)
            if err:
                w.warning = err
                continue
            day = w._order_day()
            mass, alb_mass, cost, missing, parts_txt = _kolodec_cost_and_parts(
                self.env, w.item_type, w.mark, w.steel, day
            )
            w.name = catalog.name(w.item_type, w.mark, w.steel)
            w.mass_one = mass
            w.album_mass = alb_mass
            w.cost_one = cost
            w.parts_preview = parts_txt
            warns = []
            if catalog.outside_album(w.item_type, w.mark):
                warns.append(_("вне таблицы альбома (расчётная длина)"))
            if missing:
                warns.append(_("нет цены: %s") % ", ".join(missing[:3]))
            w.warning = "; ".join(warns)

    @api.depends("cost_one", "markup_pct")
    def _compute_single_price(self):
        for w in self:
            if w.cost_one > 0:
                w.price_unit = _ceil_rub(w.cost_one * (1.0 + (w.markup_pct or 0.0) / 100.0))

    @api.depends("price_unit", "mass_one", "qty")
    def _compute_single_total(self):
        for w in self:
            q = w.qty or 0
            w.mass_total = round((w.mass_one or 0.0) * q, 1)
            w.price_total = round((w.price_unit or 0.0) * q, 2)

    @api.depends("item_type", "mark")
    def _compute_single_history(self):
        for w in self:
            if not (w.item_type and w.mark) or catalog.check(w.item_type, w.mark):
                w.history = ""
                continue
            patterns, exclude = catalog.history_patterns(w.item_type, w.mark)
            if not patterns:
                w.history = ""
                continue
            where = " AND ".join(["l.name ~* %s"] * len(patterns))
            params = list(patterns)
            if exclude:
                where += " AND NOT (%s)" % " OR ".join(["l.name ~* %s"] * len(exclude))
                params.extend(exclude)
            self.env.cr.execute(
                """
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND (%s)
                 ORDER BY o.date_order DESC LIMIT 3
                """ % where,
                tuple(params),
            )
            rows = self.env.cr.fetchall()
            if not rows:
                w.history = _("Эту марку раньше не продавали")
            else:
                w.history = "; ".join(
                    "%s ₽ — %s, %s" % (
                        "{:,.0f}".format(price).replace(",", " "),
                        (partner or "")[:28],
                        date.strftime("%m.%Y"),
                    ) for price, date, partner in rows
                )

    @api.model
    def pmk_get_catalog(self, steel="Ст3пс", order_id=False):
        """Весь справочник pmk.kolodec.ref (53 марки) с живой себестоимостью металла."""
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )
        refs = self.env["pmk.kolodec.ref"].search([], order="album, item_type, sequence")
        price_cache = {}
        groups = []
        group_map = {}

        for rec in refs:
            gkey = rec.item_type
            if gkey not in group_map:
                spec = catalog.TYPES.get(gkey, {})
                grp = {
                    "key": gkey,
                    "label": spec.get("label", gkey),
                    "album": rec.album or spec.get("album", ""),
                    "items": [],
                }
                group_map[gkey] = grp
                groups.append(grp)
            mass, _alb, cost, missing, _ptxt = _kolodec_cost_and_parts(
                self.env, rec.item_type, rec.mark, steel, day, price_cache
            )
            dims_parts = []
            if rec.length:
                dims_parts.append("L=%d" % rec.length)
            if rec.rungs:
                dims_parts.append("%d ст." % rec.rungs)
            if rec.width:
                dims_parts.append("Ш=%d" % rec.width)
            group_map[gkey]["items"].append({
                "key": "%s:%s" % (rec.item_type, rec.mark),
                "item_type": rec.item_type,
                "mark": rec.mark,
                "designation": rec.designation or rec.mark,
                "name": rec.name or rec.mark,
                "dims": ", ".join(dims_parts),
                "mass_one": mass or rec.mass or 0.0,
                "metal_cost": cost,
                "missing": ", ".join(missing[:2]) if missing else "",
                "outside": bool(rec.outside),
            })
        return {"groups": groups}

    def _save_lines(self):
        self.ensure_one()
        tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите марку изделия колодца."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
            }
            if self.line_id:
                self.line_id._pmk_update_from_picker(vals)
            else:
                self.order_id.write({"order_line": [Command.create(vals)]})
            return

        # Режим «Каталог ТПР»
        try:
            raw_rows = json.loads(self.catalog_json or "[]")
        except Exception:
            raw_rows = []
        valid = []
        for r in raw_rows or []:
            kind = r.get("item_type")
            mark = r.get("mark")
            q = int(r.get("qty") or 0)
            if not (kind and mark and q > 0) or catalog.check(kind, mark):
                continue
            valid.append({
                "name": catalog.name(kind, mark, self.steel),
                "qty": q,
                "price_unit": float(r.get("price_unit") or 0.0),
            })
        if not valid:
            raise UserError(_("Укажите количество хотя бы у одного изделия в каталоге."))
        cmds = [
            Command.create({
                "product_id": product.id,
                "name": row["name"],
                "product_uom_qty": row["qty"],
                "price_unit": row["price_unit"],
            })
            for row in valid
        ]
        if cmds:
            self.order_id.write({"order_line": cmds})

    def action_add_to_invoice(self):
        self._save_lines()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._save_lines()
        return {
            "type": "ir.actions.act_window",
            "name": _("Изделия колодцев (ТПР)"),
            "res_model": "pmk.kolodec.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "single",
                "default_steel": self.steel,
                "default_markup_pct": self.markup_pct,
            },
        }


class SaleOrderKolodecPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "kolodec",
            "label": _("Изделия колодцев (ТПР)"),
            "icon": "fa-bars",
            "method": "action_pmk_add_kolodec_wizard",
        })
        return items

    def action_pmk_add_kolodec_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Изделия колодцев (ТПР)"),
            "res_model": "pmk.kolodec.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }


_KOLODEC_QUICK_RE = re.compile(
    r"(?:^|\b)(стремянк\w*|с-?1-\d|мс-?[1-8]|мн-?1\b|скоб\w*\s+ходов|проставк\w*\s+ду|затвор-отражател|тпр\s*90[12])",
    re.I,
)


class SaleOrderLineKolodecPicker(models.Model):
    _inherit = "sale.order.line"

    def _pmk_try_expand_kolodec_text(self, text):
        src = (text or "").strip()
        if not src or not _KOLODEC_QUICK_RE.search(src):
            return None
        vals, _notes, err = kolodec_parse.parse(src)
        if err or not (vals.get("item_type") and vals.get("mark")):
            return None
        steel = vals.get("steel") or "Ст3пс"
        full_name = catalog.name(vals["item_type"], vals["mark"], steel)
        if src == full_name:
            return None
        return {"name": full_name, "qty": vals.get("qty")}

    def _pmk_apply_kolodec_expansion(self, info, drop_temp_tmpl=None):
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        self.name = info["name"]
        if k_tmpl:
            self.product_template_id = k_tmpl
            self.product_id = k_tmpl.product_variant_id
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if drop_temp_tmpl and drop_temp_tmpl.id and (not k_tmpl or drop_temp_tmpl.id != k_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            if custom_cat and drop_temp_tmpl.categ_id == custom_cat and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_kolodec_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        if k_tmpl and tmpl.id == k_tmpl.id:
            return
        info = self._pmk_try_expand_kolodec_text(tmpl.name)
        if info:
            self._pmk_apply_kolodec_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_kolodec_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        info = self._pmk_try_expand_kolodec_text(self.name)
        if info:
            self._pmk_apply_kolodec_expansion(info)

    @api.depends("product_id")
    def _compute_name(self):
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: k_tmpl
            and (l.product_id.product_tmpl_id == k_tmpl or l.product_template_id == k_tmpl)
            and l.name and not l.name.startswith("Металлоизделие колодца")
        )
        super(SaleOrderLineKolodecPicker, self - keep)._compute_name()

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        if not k_tmpl:
            return
        for line in self:
            if (line.product_template_id == k_tmpl
                    or line.product_id.product_tmpl_id == k_tmpl):
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        if k_tmpl and (self.product_template_id == k_tmpl
                       or self.product_id.product_tmpl_id == k_tmpl):
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_mode": "single",
                "default_qty": max(1, int(round(self.product_uom_qty or 1))),
                "default_price_unit": self.price_unit or 0.0,
            }
            if self.name:
                vals, _notes, err = kolodec_parse.parse(self.name)
                if not err and vals:
                    for key in ("item_type", "mark", "steel"):
                        if vals.get(key):
                            ctx["default_" + key] = vals[key]
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры изделия колодца (ТПР)"),
                "res_model": "pmk.kolodec.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()
