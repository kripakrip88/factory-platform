# -*- coding: utf-8 -*-
"""Черновик счёта идёт и за доборкой, и за вентзонтами расчёта (12.10.2026): поменяли
цену, количество, размер или цвет позиции — строки черновика пересобираются, как при
правке изделий расчёта (metal_spec.py)."""
from odoo import api, models

from .metal_spec import SPEC_WRITING

DOBOR_FIELDS = frozenset({
    "price_unit", "qty", "title", "plank_length", "coating_id", "sheet_id",
    "profile_snapshot_json", "sequence",
})
VENT_FIELDS = frozenset({
    "price_unit", "qty", "width", "length", "coating_id", "sheet_id", "sves", "sequence",
})


def _specs(lines):
    return lines.mapped("order_id.spec_id")


class DoborLineInvoice(models.Model):
    _inherit = "pmk.dobor.order.line"

    @api.model_create_multi
    def create(self, vals_list):
        spec_id = self.env.context.get("pmk_spec_id")
        if spec_id:
            spec = self.env["pmk.metal.spec"].browse(int(spec_id)).exists()
            if spec:
                for vals in vals_list:
                    if not vals.get("order_id"):
                        doc = spec.dobor_order_ids[:1]
                        if not doc:
                            doc = self.env["pmk.dobor.order"].create(spec._pmk_child_vals("pmk.dobor.order"))
                            if not spec.cat_dobor:
                                spec.with_context(**{SPEC_WRITING: True}).write({"cat_dobor": True})
                        vals["order_id"] = doc.id
        lines = super().create(vals_list)
        if not self.env.context.get(SPEC_WRITING):
            _specs(lines)._pmk_sync_draft_invoices()
        return lines

    def write(self, vals):
        if self.env.context.get(SPEC_WRITING) or not (DOBOR_FIELDS & set(vals)):
            return super().write(vals)
        res = super().write(vals)
        _specs(self)._pmk_sync_draft_invoices()
        return res

    def unlink(self):
        specs = _specs(self)
        res = super().unlink()
        if not self.env.context.get(SPEC_WRITING):
            specs._pmk_sync_draft_invoices()
        return res


class VentLineInvoice(models.Model):
    _inherit = "pmk.vent.hood"

    @api.model_create_multi
    def create(self, vals_list):
        spec_id = self.env.context.get("pmk_spec_id")
        if spec_id:
            spec = self.env["pmk.metal.spec"].browse(int(spec_id)).exists()
            if spec:
                for vals in vals_list:
                    if not vals.get("order_id"):
                        doc = spec.vent_order_ids[:1]
                        if not doc:
                            doc = self.env["pmk.vent.hood.order"].create(spec._pmk_child_vals("pmk.vent.hood.order"))
                            if not spec.cat_vent:
                                spec.with_context(**{SPEC_WRITING: True}).write({"cat_vent": True})
                        vals["order_id"] = doc.id
        lines = super().create(vals_list)
        if not self.env.context.get(SPEC_WRITING):
            _specs(lines)._pmk_sync_draft_invoices()
        return lines

    def write(self, vals):
        if self.env.context.get(SPEC_WRITING) or not (VENT_FIELDS & set(vals)):
            return super().write(vals)
        res = super().write(vals)
        _specs(self)._pmk_sync_draft_invoices()
        return res

    def unlink(self):
        specs = _specs(self)
        res = super().unlink()
        if not self.env.context.get(SPEC_WRITING):
            specs._pmk_sync_draft_invoices()
        return res
