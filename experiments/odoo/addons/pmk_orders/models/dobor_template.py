# -*- coding: utf-8 -*-
"""Справочник стандартных профилей доборных элементов (Аквилон, Конёк, Карниз, Настенный жёлоб и т.д.).

Менеджеры могут редактировать готовые шаблоны и добавлять новые через «Справочники → Шаблоны доборки»
с помощью того же построителя профиля (pmk_dobor_builder). В таблице партии доборки при клике на эскиз
любой шаблон подставляется одним нажатием, после чего можно поправить нужные полки и углы.
"""
import json
from markupsafe import Markup

from odoo import Command, api, fields, models


def _calc_snapshot_stats(raw_json):
    """Посчитать развёртку (мм), число гибов и выражение полок из profile_snapshot_json."""
    try:
        snap = json.loads(raw_json or "{}")
    except (ValueError, TypeError):
        return 0.0, 0, ""
    if not isinstance(snap, dict):
        return 0.0, 0, ""
    segs = snap.get("segs") or []
    if not isinstance(segs, list) or not segs:
        return 0.0, 0, ""

    lens = []
    for s in segs:
        if isinstance(s, dict):
            try:
                v = float(s.get("len") or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                lens.append(v)
    if not lens:
        return 0.0, 0, ""

    hem_len = float(snap.get("hemLen") or 15.0)
    hems = (1 if snap.get("hemLeft") else 0) + (1 if snap.get("hemRight") else 0)
    lock = 1 if snap.get("lock") else 0

    dev = sum(lens) + hems * hem_len + (15.0 if lock else 0.0)
    bends = max(0, len(lens) - 1) + hems + (2 if lock else 0)

    def _fmt(v):
        return str(int(round(v))) if abs(v - round(v)) < 0.05 else ("%.1f" % v).rstrip("0").rstrip(".")

    parts = [_fmt(v) for v in lens]
    if snap.get("hemLeft"):
        parts.insert(0, _fmt(hem_len))
    if snap.get("hemRight"):
        parts.append(_fmt(hem_len))
    if lock:
        parts.append("15")
    expr = "+".join(parts) if len(parts) > 1 else parts[0]
    return round(dev, 1), int(bends), expr


class DoborTemplate(models.Model):
    _name = "pmk.dobor.template"
    _inherit = ["mail.thread"]
    _description = "Шаблон профиля доборного элемента"
    _order = "sequence, id"

    name = fields.Char("Название", required=True, tracking=True)
    sequence = fields.Integer("Порядок", default=10)
    active = fields.Boolean("Активен", default=True, tracking=True)
    note = fields.Char("Описание", tracking=True)
    coating_hex = fields.Char("Цвет для эскиза", default="#475569")
    profile_snapshot_json = fields.Text("Снимок профиля (JSON)")
    sketch = fields.Html("Профиль", compute="_compute_sketch", store=True, sanitize=False)
    developed_width = fields.Float("Развёртка, мм", compute="_compute_stats", store=True, digits=(10, 1), tracking=True)
    bends = fields.Integer("Гибов", compute="_compute_stats", store=True, tracking=True)
    dev_expr = fields.Char("Полки, мм", compute="_compute_stats", store=True, tracking=True)
    product_tmpl_id = fields.Many2one(
        "product.template", "Номенклатура (типовая)",
        ondelete="set null", copy=False,
        help="Связанная позиция в «Справочники → Номенклатура → Доборные элементы / Типовые».",
    )

    @api.depends("profile_snapshot_json")
    def _compute_sketch(self):
        try:
            from odoo.addons.pmk_calc.models.dobor_report import sketch_svg
        except Exception:
            sketch_svg = None
        for rec in self:
            try:
                snapshot = json.loads(rec.profile_snapshot_json or "{}")
            except (ValueError, TypeError):
                snapshot = {}
            if not sketch_svg or not isinstance(snapshot, dict) or not snapshot.get("segs"):
                rec.sketch = False
                continue
            try:
                rec.sketch = Markup(sketch_svg(snapshot))
            except Exception:
                rec.sketch = False

    @api.depends("profile_snapshot_json")
    def _compute_stats(self):
        for rec in self:
            dev, bends, expr = _calc_snapshot_stats(rec.profile_snapshot_json)
            rec.developed_width = dev
            rec.bends = bends
            rec.dev_expr = expr

    def _sync_nomenclature_product(self):
        """Создать или обновить связанную позицию в «Номенклатура → Доборные элементы / Типовые»."""
        if self.env.context.get("pmk_dobor_tmpl_sync"):
            return
        categ = self.env.ref("pmk_orders.product_categ_type_dobor_typical", raise_if_not_found=False)
        uom = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        ProductTmpl = self.env["product.template"].sudo().with_context(pmk_dobor_tmpl_sync=True)
        ptype = (
            self.env["pmk.product.type"].sudo().search([("code", "=", "dobor")], limit=1)
            if "pmk.product.type" in self.env
            else False
        )
        for rec in self:
            parts = []
            if rec.dev_expr:
                parts.append("Полки: %s мм" % rec.dev_expr)
            if rec.developed_width:
                dw = int(round(rec.developed_width)) if abs(rec.developed_width - round(rec.developed_width)) < 0.05 else rec.developed_width
                parts.append("развёртка %s мм" % dw)
            if rec.bends:
                parts.append("гибов: %d" % rec.bends)
            desc = "Типовой доборный элемент" + (" (%s)" % ", ".join(parts) if parts else "")
            if rec.note:
                desc = "%s. %s" % (desc, rec.note)

            pt = rec.product_tmpl_id
            if not pt and categ:
                pt = ProductTmpl.with_context(active_test=False).search([
                    ("name", "=", rec.name),
                    ("categ_id", "=", categ.id),
                ], limit=1)
            if pt:
                vals = {"name": rec.name, "active": rec.active, "description_sale": desc}
                if categ and pt.categ_id != categ:
                    vals["categ_id"] = categ.id
                pt.write(vals)
            else:
                vals = {
                    "name": rec.name,
                    "type": "service",
                    "sale_ok": True,
                    "purchase_ok": False,
                    "list_price": 0.0,
                    "invoice_policy": "order",
                    "active": rec.active,
                    "description_sale": desc,
                    "taxes_id": [Command.clear()],
                    "supplier_taxes_id": [Command.clear()],
                }
                if uom:
                    vals["uom_id"] = uom.id
                if categ:
                    vals["categ_id"] = categ.id
                if "pmk_prod_type" in ProductTmpl._fields:
                    vals["pmk_prod_type"] = "dobor"
                if ptype and "pmk_product_type_id" in ProductTmpl._fields:
                    vals["pmk_product_type_id"] = ptype.id
                pt = ProductTmpl.create(vals)
            if rec.product_tmpl_id != pt:
                rec.with_context(pmk_dobor_tmpl_sync=True).write({"product_tmpl_id": pt.id})

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_nomenclature_product()
        return recs

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("pmk_dobor_tmpl_sync") and (
            {"name", "active", "profile_snapshot_json", "note"} & set(vals)
        ):
            self._sync_nomenclature_product()
        return res

    def unlink(self):
        pts = self.mapped("product_tmpl_id").exists()
        res = super().unlink()
        if pts:
            pts.sudo().write({"active": False})
        return res

    @api.model
    def pmk_list_templates(self):
        """Список активных шаблонов для построителя в таблице партии доборки."""
        recs = self.search([("active", "=", True)], order="sequence, id")
        return [
            {
                "id": r.id,
                "name": r.name,
                "note": r.note or "",
                "profile_snapshot_json": r.profile_snapshot_json or "",
                "developed_width": r.developed_width,
                "bends": r.bends,
                "dev_expr": r.dev_expr or "",
                "product_id": r.product_tmpl_id.product_variant_id.id if r.product_tmpl_id else 0,
            }
            for r in recs
        ]

    @api.model
    def pmk_save_template(self, name, profile_snapshot_json):
        """Быстро сохранить нарисованный профиль в справочник шаблонов доборки."""
        title = (name or "").strip()
        if not title or not (profile_snapshot_json or "").strip():
            return False
        rec = self.create({
            "name": title,
            "profile_snapshot_json": profile_snapshot_json,
        })
        return {
            "id": rec.id,
            "name": rec.name,
            "note": rec.note or "",
            "profile_snapshot_json": rec.profile_snapshot_json or "",
            "developed_width": rec.developed_width,
            "bends": rec.bends,
            "dev_expr": rec.dev_expr or "",
        }
