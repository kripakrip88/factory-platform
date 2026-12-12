# -*- coding: utf-8 -*-
"""Металлоизделия колодцев (ТПР) → расчёт изделием «Конструкций» со спецификацией (2026-12-11).

Работает в двух сценариях:
  1. Из счёта («Создать → Расчёт»): хук _pmk_fill_spec_product_details автоматически
     распознаёт строки ТПР (стремянки, МС, МН1, ЗО, К1, проставки) и заполняет
     внутри созданного изделия расчёта pmk.metal.spec.product всю спецификацию металла
     (уголки, круги, листы, покупные детали).
  2. Из калькулятора «Металлоизделия колодцев» (кнопка «В расчёт»): переносит все
     строки калькулятора в расчёт (указанный → главный расчёт сделки → новый).
"""
import json
import re

from odoo import _, fields, models
from odoo.exceptions import UserError

from ..tools import catalog, parse as kolodec_parse

_LEN_MM_RE = re.compile(r"\bL\s*=\s*(\d+(?:[.,]\d+)?)", re.I)
_RECT_MM_RE = re.compile(r"(\d{2,4})\s*[×xх]\s*(\d{2,4})(?!\s*[×xх]\s*\d)", re.I)
_BUY_RE = re.compile(r"^(Болт|Гайка|Шайба|Шпилька)\s+(М[\d.,]+(?:[×xх]\d+)?)\s*(ГОСТ\s*[\d.\-]+)?", re.I)
_BUY_TYPE = {"болт": "bolt", "гайка": "nut", "шайба": "washer", "шпилька": "stud"}


def _detail_from_part(env, name, qty, unit_mass, metal, materials, steel, price_unit=0.0):
    """Сконвертировать одну деталь изделия колодца в словарь для spec._pmk_konstr_put."""
    short_name = (name or "").split(" — ")[0].strip()
    if metal and materials:
        # Ищем первый подходящий материал, который есть в справочнике проката или листа
        Profile = env["pmk.metal.profile"]
        Sheet = env["pmk.metal.sheet"]
        for mat in materials:
            if not isinstance(mat, (list, tuple)) or len(mat) < 2:
                continue
            if mat[0] == "profile" and len(mat) >= 3:
                prof = Profile.search(
                    [("profile_type", "=", mat[1]), ("size_label", "=", mat[2])], limit=1
                )
                if prof:
                    m_len = _LEN_MM_RE.search(name or "")
                    if m_len:
                        length_mm = float(m_len.group(1).replace(",", "."))
                    elif prof.mass_per_meter:
                        length_mm = round(float(unit_mass or 0.0) / prof.mass_per_meter * 1000.0)
                    else:
                        length_mm = 0.0
                    return {
                        "name": short_name,
                        "kind": "linear",
                        "profile_type": mat[1],
                        "size": mat[2],
                        "length": length_mm,
                        "qty": qty,
                        "grade": steel or False,
                    }
            elif mat[0] == "sheet":
                thick = float(mat[1] or 0.0)
                if thick and Sheet.search([("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", thick)], limit=1):
                    d = {
                        "name": short_name,
                        "thickness": thick,
                        "qty": qty,
                        "grade": steel or False,
                    }
                    # Если в названии есть прямоугольник a×b и его масса совпадает с unit_mass (±3%) —
                    # передаём как лист a×b (для раскроя), иначе — по массе (кольца, фланцы, сложный контур).
                    m_rect = _RECT_MM_RE.search(name or "")
                    if m_rect and unit_mass:
                        a_mm = float(m_rect.group(1))
                        b_mm = float(m_rect.group(2))
                        rect_mass = a_mm * b_mm * thick * 7.85e-6
                        if rect_mass > 0 and abs(rect_mass - float(unit_mass)) / rect_mass < 0.03:
                            d.update(kind="sheet", a=a_mm, b=b_mm)
                            return d
                    d.update(kind="mass", mass=float(unit_mass or 0.0))
                    return d

    # Покупное изделие (шпильки, гайки, уплотнение и т. п.)
    m = _BUY_RE.match(name or "")
    d = {
        "name": short_name,
        "kind": "fastener",
        "qty": qty,
        "weight": float(unit_mass or 0.0),
        "price_unit": float(price_unit or 0.0),
        "label": name or short_name,
        "type": "other",
    }
    if m:
        d.update(
            type=_BUY_TYPE.get(m.group(1).lower(), "other"),
            size=m.group(2).replace("x", "×").replace("х", "×"),
            gost=(m.group(3) or "").strip() or False,
        )
    return d


def _kolodec_catalog_details(env, kind, mark, steel):
    """Собрать список details для spec._pmk_konstr_put прямо по альбому (kind, mark, steel)."""
    if not (kind and mark) or catalog.check(kind, mark):
        return []
    diameter = catalog.BENT_ROUND.get(kind)
    bend_k = env["pmk.kolodec.bend"]._pmk_factor(diameter) if diameter else None
    out = []
    for p in catalog.parts(kind, mark, bend_k):
        out.append(_detail_from_part(
            env,
            name=p["name"],
            qty=p["qty"],
            unit_mass=p["unit_mass"],
            metal=p["metal"],
            materials=p.get("material") or [],
            steel=steel,
            price_unit=0.0,
        ))
    return out


class KolodecLineKonstr(models.Model):
    _inherit = "pmk.kolodec.line"

    konstr_product_id = fields.Many2one(
        "pmk.metal.spec.product", "Изделие в расчёте", copy=False,
        ondelete="set null", index=True,
    )

    def _pmk_konstr_details(self):
        self.ensure_one()
        out = []
        for part in self.part_ids.filtered("name").sorted(lambda p: (p.sequence, p.id)):
            mats = []
            if part.material:
                try:
                    m = json.loads(part.material)
                    mats = [m] if isinstance(m, list) and m and isinstance(m[0], str) else (m or [])
                except Exception:
                    mats = []
            elif part.metal and part.thickness:
                mats = [("sheet", part.thickness)]
            out.append(_detail_from_part(
                self.env,
                name=part.name,
                qty=part.qty,
                unit_mass=part.unit_mass,
                metal=part.metal,
                materials=mats,
                steel=self.steel,
                price_unit=part.price_unit,
            ))
        return out


class KolodecCalcKonstr(models.Model):
    _inherit = "pmk.kolodec.calc"

    spec_id = fields.Many2one(
        "pmk.metal.spec", "Расчёт", index=True, copy=False, ondelete="set null",
        help="Куда изделия колодцев переносятся изделиями «Конструкций» (кнопка «В расчёт»). "
             "Пусто — главный расчёт сделки или новый.",
    )

    def _pmk_target_spec(self):
        self.ensure_one()
        if self.spec_id:
            return self.spec_id
        Spec = self.env["pmk.metal.spec"]
        deal = self.opportunity_id
        if deal and "spec_ids" in deal._fields:
            from odoo.addons.pmk_deal.models.deal_money import main_spec
            spec = main_spec(deal.spec_ids)
            if spec:
                return spec
        vals = {"partner_id": self.partner_id.id or (deal.partner_id.id if deal else False)}
        if deal and "opportunity_id" in Spec._fields:
            vals["opportunity_id"] = deal.id
        return Spec.create(vals)

    def _pmk_to_konstr(self, spec):
        self.ensure_one()
        products = self.env["pmk.metal.spec.product"]
        for line in self.line_ids.filtered(lambda l: l.name and l._pmk_ok()).sorted(lambda l: (l.sequence, l.id)):
            product = spec._pmk_konstr_put(
                line.name, line.qty, line.price_unit, line._pmk_konstr_details(),
                product=line.konstr_product_id,
            )
            line.konstr_product_id = product
            products |= product
        if self.spec_id != spec:
            self.spec_id = spec
        return products

    def action_kolodec_to_spec(self):
        """«В расчёт»: изделия колодцев — изделиями «Конструкций» со спецификацией; открыть расчёт."""
        self.ensure_one()
        if not self.line_ids.filtered(lambda l: l.name and l._pmk_ok()):
            raise UserError(_("Нет изделий колодцев, которые можно перенести: впишите марку (например, «с1-04 10шт»)."))
        spec = self._pmk_target_spec()
        products = self._pmk_to_konstr(spec)
        self.message_post(
            body=_("Перенесено в расчёт %(spec)s: изделий %(n)d.", spec=spec.display_name, n=len(products)),
            subtype_xmlid="mail.mt_note",
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": "pmk.metal.spec",
            "res_id": spec.id,
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "current",
        }


class SaleOrderKolodecSpecFill(models.Model):
    _inherit = "sale.order"

    def _pmk_fill_spec_product_details(self, spec, line, product):
        """Автозаполнение спецификации металла в расчёте при «Создать → Расчёт» из счёта
        для строк с металлоизделиями колодцев (ТПР)."""
        if super()._pmk_fill_spec_product_details(spec, line, product):
            return True
        k_tmpl = self.env.ref("pmk_kolodec.product_kolodec_typical", raise_if_not_found=False)
        tmpl = line.product_template_id or line.product_id.product_tmpl_id
        is_kolodec = bool(k_tmpl and tmpl == k_tmpl)
        if not is_kolodec and not (line.name and ("тпр 901-09" in line.name.lower() or "тпр 902-09" in line.name.lower())):
            return False
        vals, _notes, err = kolodec_parse.parse(line.name or "")
        if err or not (vals.get("item_type") and vals.get("mark")):
            return False
        details = _kolodec_catalog_details(
            self.env, vals["item_type"], vals["mark"], vals.get("steel") or "Ст3пс"
        )
        if not details:
            return False
        qty = max(1, int(round(line.product_uom_qty or 1)))
        spec._pmk_konstr_put(line.name or product.name, qty, line.price_unit, details, product=product)
        return True
