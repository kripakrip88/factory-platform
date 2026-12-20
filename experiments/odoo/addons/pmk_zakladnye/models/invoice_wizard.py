# -*- coding: utf-8 -*-
"""Быстрый подбор закладных изделий МН (серии 1.400-15 и 1.400-6/76) прямо из счёта (2026-12-11).

Два режима в одном окне (переключатель сверху):
  • «Партия (таблица)» — быстрый OWL-грид (стрелки, Enter → следующая марка, вставка из Excel)
    + общий коэффициент наценки к себестоимости металла;
  • «Одна закладная (подробно)» — быстрый ввод («мн 201-5 12шт», «мн 104-1 1200 10шт»,
    «м1-9-7 4шт»), состав (пластина, анкеры, шайбы), шов, себестоимость металла и история продаж.
"""
import json
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from ..tools import catalog

_M_QTY_RE = re.compile(r"(?:(?<=\s)|^)(\d+(?:[.,]\d+)?)\s*(?:пог\.?\s*м\.?|п\.?\s*м\.?|м\.?)(?=\s|$)", re.I)


def _parse_zk_for_invoice(text):
    """Разбор марки для счёта: поддерживает погонные без длины L как «пог. м» (1 пог. м = L1000).
    → {"mark", "series", "length", "calc_length", "qty", "pogon", "uom"} или {"error"}."""
    src = (text or "").strip()
    if not src:
        return {"error": "пустая строка"}

    # Если явно указаны метры («мн 104-1 10,5м» или «мн 104-1 10 пог.м»)
    m_qty = None
    probe = src
    mm = _M_QTY_RE.search(src)
    if mm:
        m_qty = float(mm.group(1).replace(",", "."))
        probe = (src[:mm.start()] + " " + src[mm.end():]).strip()

    res = catalog.parse(probe)
    if not res.get("error"):
        if m_qty is not None and res.get("pogon") and not res.get("length"):
            return {**res, "calc_length": 1000.0, "uom": "m", "qty": m_qty}
        return {**res, "calc_length": res.get("length") or 0.0, "uom": "pcs"}

    # Погонное без длины («мн 104-1» или «мн 104-1 10,5м») → считаем в пог. м (L = 1000 мм)
    mark = res.get("mark")
    if mark and catalog.is_pogon(mark) and "погонное" in (res.get("error") or ""):
        series = catalog.series_of(mark)
        return {
            "mark": mark,
            "series": series,
            "length": 0.0,
            "calc_length": 1000.0,
            "qty": m_qty,
            "pogon": True,
            "uom": "m",
        }
    return res


def _zk_invoice_name(mark, series, length=0.0):
    """Наименование закладной в печатную форму счёта (начинается с «Закладная деталь»,
    чтобы Odoo sol_product_many2one не срезал префикс «Закладное изделие»)."""
    s_label = catalog.series_label(series)
    len_part = (" L=%g мм" % length) if length else ""
    if s_label:
        return "Закладная деталь %s%s (серия %s)" % (mark, len_part, s_label)
    return "Закладная деталь %s%s" % (mark, len_part)


def _zk_metal_cost(env, comp, day, grade_name=None, rebar_grade_name=None):
    """Себестоимость металла (₽) на 1 закладную по актуальным прайсам на дату day.
    → (cost_rub, missing_list)."""
    if not comp:
        return 0.0, []
    Sheet = env["pmk.metal.sheet"]
    Profile = env["pmk.metal.profile"]
    total = 0.0
    missing = []
    sheet_cache = {}
    rebar_cache = {}

    for part in comp:
        mass_total = (part.get("mass") or 0.0) * (part.get("qty") or 1)
        if mass_total <= 0:
            continue
        kind = part.get("kind")
        if kind == "sheet":
            thick = float(part.get("thickness") or 0.0)
            if thick not in sheet_cache:
                sheet = Sheet.search(
                    [("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", thick)], limit=1
                )
                price_per_kg = 0.0
                if sheet and sheet.product_tmpl_id:
                    tmpl = sheet.product_tmpl_id
                    seller = tmpl._pmk_find_seller(day, grade=grade_name or None)
                    if seller:
                        if tmpl._pmk_is_sqm():
                            m_sqm = sheet.mass_per_sqm or 0.0
                            if m_sqm > 0:
                                price_per_kg = seller.price_discounted / m_sqm
                        else:
                            per_unit = sheet._pmk_mass_per_unit(tmpl)
                            if per_unit:
                                price_per_kg = seller.price_discounted / per_unit
                sheet_cache[thick] = price_per_kg
            p_kg = sheet_cache[thick]
            if p_kg > 0:
                total += mass_total * p_kg
            else:
                lbl = "лист %g мм" % thick
                if lbl not in missing:
                    missing.append(lbl)
        elif kind == "rebar":
            d = part.get("d")
            d_key = "%g" % float(d or 0)
            if d_key not in rebar_cache:
                prof = Profile.search(
                    [("profile_type", "=", "Арматура"), ("size_label", "=", "d" + d_key)], limit=1
                )
                price_per_kg = 0.0
                if prof and prof.product_tmpl_id:
                    tmpl = prof.product_tmpl_id
                    r_grade = rebar_grade_name or (grade_name if grade_name in ('А240', 'А400', 'А500С', '25Г2С') else None)
                    seller = tmpl._pmk_find_seller(day, grade=r_grade)
                    if seller:
                        per_unit = prof._pmk_mass_per_unit(tmpl)
                        if per_unit:
                            price_per_kg = seller.price_discounted / per_unit
                rebar_cache[d_key] = price_per_kg
            p_kg = rebar_cache[d_key]
            if p_kg > 0:
                total += mass_total * p_kg
            else:
                lbl = "арматура Ø%s" % d_key
                if lbl not in missing:
                    missing.append(lbl)
        elif kind == "angle":
            ptype = part.get("profile_type") or "Уголок равнополочный"
            sz = part.get("size") or ""
            akey = (ptype, sz)
            if akey not in rebar_cache:
                prof = Profile.search(
                    [("profile_type", "=", ptype), ("size_label", "in", [sz, sz.replace("x", "х")])], limit=1
                )
                price_per_kg = 0.0
                if prof and prof.product_tmpl_id:
                    tmpl = prof.product_tmpl_id
                    seller = tmpl._pmk_find_seller(day, grade=grade_name or None) or tmpl._pmk_find_seller(day)
                    if seller:
                        per_unit = prof._pmk_mass_per_unit(tmpl)
                        if per_unit:
                            price_per_kg = seller.price_discounted / per_unit
                rebar_cache[akey] = price_per_kg
            p_kg = rebar_cache[akey]
            if p_kg > 0:
                total += mass_total * p_kg
            else:
                lbl = "уголок %s" % sz
                if lbl not in missing:
                    missing.append(lbl)

    return round(total, 2), missing


def _parse_invoice_line_name(text):
    """Разобрать обратно «Закладная деталь МН 201-5 (серия 1.400-15)» или «МН 104-1 L=1200 мм»."""
    src = (text or "").strip()
    if not src:
        return {}
    cleaned = re.sub(r"^Закладн\w*\s+детал\w*\s+", "", src, flags=re.I)
    cleaned = re.sub(r"\(сери[^)]*\)", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\bL\s*=\s*(\d+(?:[.,]\d+)?)\s*мм\b", r"L\1", cleaned, flags=re.I)
    cleaned = cleaned.strip(" ,;.")
    res = catalog.parse(cleaned)
    return res if not res.get("error") else {}


class ZkInvoiceWizard(models.TransientModel):
    _name = "pmk.zk.invoice.wizard"
    _inherit = ["pmk.user.coef.mixin"]
    _pmk_coef_fields = ("markup_coef",)
    _description = "Подбор закладных изделий МН в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    line_id = fields.Many2one("sale.order.line", "Редактируемая строка", ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")

    mode = fields.Selection(
        [
            ("catalog", "Каталог (по номерам)"),
            ("batch", "Партия (таблица)"),
            ("single", "Одна закладная (подробно)"),
        ],
        string="Режим ввода", required=True, default="catalog",
    )
    markup_coef = fields.Float(
        "Коэф.", digits=(6, 2), default=0.0,
        help="Коэффициент наценки к себестоимости металла (например, 1,8 или 2,0). "
             "Если > 0 — цена за шт подставляется автоматически (можно поправить руками).",
    )

    # ── Режим «Партия (таблица)» и «Каталог (по номерам)» ────────────────
    batch_json = fields.Text("Партия (JSON)", default="[]")
    catalog_json = fields.Text("Каталог (JSON)", default="[]")

    # ── Режим «Одна закладная (подробно)» ────────────────────────────────
    quick_text = fields.Char(
        "Быстрый ввод",
        help="Например: «мн 201-5 12шт», «мн 104-1 1200 10шт» или «м1-9-7 4шт».",
    )
    parse_error = fields.Char("Ошибка разбора", readonly=True)
    steel_grade_id = fields.Many2one(
        "pmk.metal.grade",
        string="Марка листа",
        default=lambda self: self._default_steel_grade_id(),
    )
    rebar_grade_id = fields.Many2one(
        "pmk.metal.grade",
        string="Марка арматуры",
        default=lambda self: self._default_rebar_grade_id(),
    )
    mark = fields.Char("Марка", default="МН 201-5")

    @api.model
    def _default_steel_grade_id(self):
        last = self.search(
            [("create_uid", "=", self.env.uid), ("steel_grade_id", "!=", False)],
            order="id desc", limit=1,
        )
        if last and last.steel_grade_id:
            return last.steel_grade_id.id
        Grade = self.env["pmk.metal.grade"]
        g = Grade.search([("name", "=", "Ст3сп")], limit=1) or Grade.search([], limit=1)
        return g.id if g else False

    @api.model
    def _default_rebar_grade_id(self):
        last = self.search(
            [("create_uid", "=", self.env.uid), ("rebar_grade_id", "!=", False)],
            order="id desc", limit=1,
        )
        if last and last.rebar_grade_id:
            return last.rebar_grade_id.id
        Grade = self.env["pmk.metal.grade"]
        g = Grade.search([("name", "=", "А500С")], limit=1) or Grade.search([("name", "=", "А400")], limit=1)
        return g.id if g else False
    uom_mode = fields.Selection(
        [("pcs", "шт"), ("m", "пог. м")],
        string="Единица", default="pcs", required=True,
    )
    length = fields.Float("Длина, мм", digits=(10, 0), default=0.0)
    is_pogon = fields.Boolean("Погонное", compute="_compute_single_preview")
    qty = fields.Float("Количество", digits=(10, 2), default=1.0)
    price_unit = fields.Float(
        "Цена за шт, ₽", digits=(12, 2),
        compute="_compute_single_price", store=True, readonly=False,
    )

    name = fields.Char("Наименование в счёт", compute="_compute_single_preview")
    series_label = fields.Char("Серия", compute="_compute_single_preview")
    plate = fields.Char("Пластина", compute="_compute_single_preview")
    anchors = fields.Char("Анкеры", compute="_compute_single_preview")
    weld = fields.Char("Шов", compute="_compute_single_preview")
    comp_text = fields.Text("Состав на 1 шт", compute="_compute_single_preview")
    mass_one = fields.Float("Масса 1 шт, кг", digits=(10, 2), compute="_compute_single_preview")
    mass_total = fields.Float("Масса всего, кг", digits=(10, 1), compute="_compute_single_total")
    metal_cost = fields.Float("Металл (себест.), ₽", digits=(12, 2), compute="_compute_single_preview")
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_single_total")
    warning = fields.Char("Внимание", compute="_compute_single_preview")
    history = fields.Char("Прошлые продажи", compute="_compute_single_history")

    @api.onchange("quick_text")
    def _onchange_quick_text(self):
        if not (self.quick_text or "").strip():
            self.parse_error = False
            return
        res = _parse_zk_for_invoice(self.quick_text)
        if res.get("error"):
            self.parse_error = res["error"]
            return
        self.parse_error = False
        self.mark = res["mark"]
        self.uom_mode = res.get("uom") or "pcs"
        self.length = res.get("length") or 0.0
        if res.get("qty"):
            self.qty = res["qty"]

    @api.onchange("mark")
    def _onchange_mark(self):
        raw = (self.mark or "").strip()
        if not raw:
            return
        res = _parse_zk_for_invoice(raw)
        if not res.get("error"):
            if res.get("pogon") and not self.length:
                self.uom_mode = "m"
            elif not res.get("pogon"):
                self.uom_mode = "pcs"
                self.length = 0.0

    @api.depends("mark", "length", "uom_mode")
    def _compute_single_preview(self):
        for w in self:
            w.name = ""
            w.series_label = ""
            w.plate = ""
            w.anchors = ""
            w.weld = ""
            w.comp_text = ""
            w.mass_one = 0.0
            w.metal_cost = 0.0
            w.warning = ""
            w.is_pogon = False

            raw_mark = (w.mark or "").strip()
            if not raw_mark:
                continue
            probe = raw_mark
            if w.uom_mode == "pcs" and w.length:
                probe = "%s L%g" % (raw_mark, w.length)
            res = _parse_zk_for_invoice(probe)
            if res.get("error"):
                if res.get("mark") and catalog.is_pogon(res["mark"]):
                    w.is_pogon = True
                w.warning = res["error"]
                continue

            mark = res["mark"]
            series = res["series"]
            pogon = bool(res.get("pogon"))
            w.is_pogon = pogon

            if pogon and w.uom_mode == "pcs":
                if not w.length:
                    w.warning = _("%s — погонное: укажите длину L (мм) или выберите единицу «пог. м».") % mark
                    continue
                length = w.length
                calc_length = w.length
            elif pogon:
                length = 0.0
                calc_length = 1000.0
            else:
                length = 0.0
                calc_length = 0.0

            M, ms, why = catalog.model(series, mark, calc_length)
            if not M:
                w.warning = why
                continue

            info = catalog.summary(M, ms)
            comp = catalog.composition(M, ms)
            day = (fields.Date.to_date(w.order_id.date_order)
                   if w.order_id and w.order_id.date_order
                   else fields.Date.context_today(self))
            grade_name = w.steel_grade_id.name if w.steel_grade_id else None
            rebar_grade_name = w.rebar_grade_id.name if w.rebar_grade_id else None
            cost, missing = _zk_metal_cost(self.env, comp, day, grade_name=grade_name, rebar_grade_name=rebar_grade_name)

            w.name = _zk_invoice_name(mark, series, length)
            w.series_label = catalog.series_label(series)
            w.plate = info["plate"]
            w.anchors = info["anchors"]
            w.weld = info["weld"]
            w.mass_one = round(info["mass"] or 0.0, 2)
            w.metal_cost = cost
            w.comp_text = "\n".join(
                "%d. %s — %d шт (%.2f кг)" % (p["pos"], p["name"], p["qty"], p["mass"] * p["qty"])
                for p in comp
            )
            notes = []
            if missing:
                notes.append(_("нет в прайсах: %s") % ", ".join(missing))
            if info.get("warn"):
                notes.append("; ".join(info["warn"][:2]))
            w.warning = " · ".join(notes)

    @api.depends("metal_cost", "markup_coef")
    def _compute_single_price(self):
        for w in self:
            if w.markup_coef and w.markup_coef > 0 and w.metal_cost:
                raw = w.metal_cost * w.markup_coef
                w.price_unit = float(int(raw) + (1 if raw > int(raw) else 0))

    @api.depends("price_unit", "mass_one", "qty")
    def _compute_single_total(self):
        for w in self:
            q = w.qty or 0
            w.mass_total = round((w.mass_one or 0.0) * q, 1)
            w.price_total = round((w.price_unit or 0.0) * q, 2)

    @api.depends("mark")
    def _compute_single_history(self):
        for w in self:
            m_clean = (w.mark or "").strip()
            if not m_clean:
                w.history = ""
                continue
            pat = re.sub(r"\s+", r"\\s*", re.escape(m_clean))
            self.env.cr.execute("""
                SELECT l.price_unit, o.date_order, p.name
                  FROM sale_order_line l JOIN sale_order o ON o.id = l.order_id
                  LEFT JOIN res_partner p ON p.id = o.partner_id
                 WHERE o.state != 'cancel' AND l.price_unit > 0
                   AND l.name ~* %s
                 ORDER BY o.date_order DESC LIMIT 3
            """, (pat,))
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
    def pmk_catalog_groups(self):
        """Сгруппированный каталог всех марок серий 1.400-15 и 1.400-6/76 для быстрого выбора."""
        idx = catalog.index()

        def _nat_key(s):
            return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s or "")]

        groups = {}
        for _k, (series, rec, pogon) in idx.items():
            if series == "15":
                mark = rec.get("Изделие") or ""
                grp = (rec.get("Группа") or mark.split("-")[0]).strip()
                a = rec.get("Размер пластины, мм [А]") or ""
                b = rec.get("Размер пластины, мм [B]") or ""
                t = rec.get("Размер пластины, мм [б]") or ""
                plate = ("%s×%s×%s" % (a, b, t)) if (a and b and t) else (("%s×%s (пог.)" % (a, t)) if (a and t) else "")
                raw_mass = str(rec.get("Итого, кг") or "").replace(",", ".")
                try:
                    mass = round(float(raw_mass), 2)
                except ValueError:
                    mass = 0.0
            else:
                it, _page = rec
                mark = it.get("mark") or ""
                grp = mark.split("-")[0].strip()
                pl = it.get("plate") or {}
                plate = ("%s×%s×%s" % (pl.get("A", ""), pl.get("B", ""), pl.get("t", ""))) if pl.get("A") else ""
                mass = round(float(it.get("mass_total") or 0.0), 2)

            if not mark:
                continue
            gkey = (series, grp)
            if gkey not in groups:
                groups[gkey] = {
                    "id": "%s:%s" % (series, grp),
                    "series": series,
                    "series_label": catalog.series_label(series),
                    "name": grp,
                    "pogon": bool(pogon),
                    "items": [],
                }
            if pogon:
                groups[gkey]["pogon"] = True
            groups[gkey]["items"].append({
                "mark": mark,
                "series": series,
                "pogon": bool(pogon),
                "uom": "m" if pogon else "pcs",
                "uom_label": "пог. м" if pogon else "шт",
                "plate": plate,
                "mass": mass,
            })

        result = []
        for gkey in sorted(groups.keys(), key=lambda x: (0 if x[0] == "15" else 1, _nat_key(x[1]))):
            g = groups[gkey]
            g["items"].sort(key=lambda it: _nat_key(it["mark"]))
            g["count"] = len(g["items"])
            result.append(g)
        return result

    @api.model
    def pmk_preview_batch(self, rows, order_id=False, grade_id=False, rebar_grade_id=False):
        """Фоновый разбор марок, расчёт массы и себестоимости металла для быстрого грида."""
        order = self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"]
        day = (fields.Date.to_date(order.date_order)
               if order and order.date_order
               else fields.Date.context_today(self))
        out = []
        for r in rows or []:
            uid = r.get("uid")
            text = (r.get("mark") or "").strip()
            if not text:
                out.append({
                    "uid": uid, "mark_norm": "", "parsed_qty": 0, "plate": "",
                    "anchors": "", "mass_one": 0.0, "metal_cost": 0.0,
                    "missing": "", "error": "",
                })
                continue
            res = _parse_zk_for_invoice(text)
            if res.get("error"):
                out.append({
                    "uid": uid, "mark_norm": "", "parsed_qty": 0, "plate": "",
                    "anchors": "", "mass_one": 0.0, "metal_cost": 0.0,
                    "uom": "pcs", "uom_label": "шт", "pogon": False,
                    "missing": "", "error": res["error"],
                })
                continue
            mark = res["mark"]
            series = res["series"]
            length = res.get("length") or 0.0
            calc_length = res.get("calc_length") or 0.0
            uom = res.get("uom") or "pcs"
            M, ms, why = catalog.model(series, mark, calc_length)
            if not M:
                out.append({
                    "uid": uid, "mark_norm": mark, "parsed_qty": res.get("qty") or 0,
                    "plate": "", "anchors": "", "mass_one": 0.0, "metal_cost": 0.0,
                    "uom": uom, "uom_label": "пог. м" if uom == "m" else "шт",
                    "pogon": bool(res.get("pogon")),
                    "missing": "", "error": why,
                })
                continue
            info = catalog.summary(M, ms)
            comp = catalog.composition(M, ms)
            cost, missing = _zk_metal_cost(self.env, comp, day, grade_name=grade_name, rebar_grade_name=rebar_grade_name)
            mark_norm = mark + ((" L%g" % length) if length else "")
            out.append({
                "uid": uid,
                "mark_norm": mark_norm,
                "parsed_qty": res.get("qty") or 0,
                "plate": info["plate"],
                "anchors": info["anchors"],
                "mass_one": round(info["mass"] or 0.0, 2),
                "metal_cost": cost,
                "uom": uom,
                "uom_label": "пог. м" if uom == "m" else "шт",
                "pogon": bool(res.get("pogon")),
                "missing": ", ".join(missing),
                "error": "",
            })
        return out

    def _save_lines(self):
        self.ensure_one()
        tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()

        uom_unit = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        uom_meter = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)

        if self.mode == "single":
            if not self.name:
                raise UserError(self.warning or _("Укажите корректную марку закладной (например, МН 201-5)."))
            if (self.qty or 0) <= 0:
                raise UserError(_("Количество должно быть больше нуля."))
            use_meter = self.is_pogon and self.uom_mode == "m"
            uom_rec = uom_meter if (use_meter and uom_meter) else uom_unit
            vals = {
                "product_id": product.id,
                "name": self.name,
                "product_uom_qty": self.qty,
                "price_unit": self.price_unit,
                "pmk_zk_unit_weight_kg": round(float(self.mass_one or 0.0), 3),
                "pmk_zk_steel_grade_id": self.steel_grade_id.id or False,
                "pmk_zk_rebar_grade_id": self.rebar_grade_id.id or False,
            }
            if uom_rec:
                vals["product_uom_id"] = uom_rec.id
            if self.line_id:
                self.line_id._pmk_update_from_picker(vals)
            else:
                self.order_id.write({"order_line": [Command.create(vals)]})
            return

        # Режим «Партия (таблица)» или «Каталог (по номерам)»
        src_json = self.catalog_json if self.mode == "catalog" else self.batch_json
        try:
            raw_rows = json.loads(src_json or "[]")
        except Exception:
            raw_rows = []
        valid = []
        errors = []
        for idx, r in enumerate(raw_rows or [], start=1):
            text = (r.get("mark") or "").strip()
            if not text:
                continue
            res = _parse_zk_for_invoice(text)
            if res.get("error"):
                errors.append(_("Строка %d («%s»): %s") % (idx, text, res["error"]))
                continue
            mark = res["mark"]
            series = res["series"]
            length = res.get("length") or 0.0
            calc_length = res.get("calc_length") or 0.0
            uom = res.get("uom") or "pcs"
            M, _ms, why = catalog.model(series, mark, calc_length)
            if not M:
                errors.append(_("Строка %d (%s): %s") % (idx, mark, why))
                continue
            info_s = catalog.summary(M, _ms)
            mass_one = round(float(info_s.get("mass") or 0.0), 3)
            qty = float(r.get("qty") or 0) or float(res.get("qty") or 1)
            uom_rec = uom_meter if (uom == "m" and uom_meter) else uom_unit
            valid.append({
                "name": _zk_invoice_name(mark, series, length),
                "qty": max(0.01, qty) if uom == "m" else max(1.0, qty),
                "price_unit": float(r.get("price_unit") or 0.0),
                "uom_id": uom_rec.id if uom_rec else False,
                "mass_one": mass_one,
            })
        if errors:
            raise UserError("\n".join(errors))
        if not valid:
            raise UserError(_("Введите хотя бы одну марку закладной (например, МН 201-5)."))
        cmds = []
        for row in valid:
            line_vals = {
                "product_id": product.id,
                "name": row["name"],
                "product_uom_qty": row["qty"],
                "price_unit": row["price_unit"],
                "pmk_zk_unit_weight_kg": row.get("mass_one") or 0.0,
                "pmk_zk_steel_grade_id": self.steel_grade_id.id or False,
                "pmk_zk_rebar_grade_id": self.rebar_grade_id.id or False,
            }
            if row["uom_id"]:
                line_vals["product_uom_id"] = row["uom_id"]
            cmds.append(Command.create(line_vals))
        if cmds:
            self.order_id.write({"order_line": cmds})

    def action_add_to_invoice(self):
        self._save_lines()
        return {"type": "ir.actions.act_window_close"}

    def action_add_and_next(self):
        self._save_lines()
        return {
            "type": "ir.actions.act_window",
            "name": _("Закладные изделия МН"),
            "res_model": "pmk.zk.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.order_id.id,
                "default_mode": "single",
                "default_markup_coef": self.markup_coef,
            },
        }


class SaleOrderZkPicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "zk",
            "label": _("Закладная МН (1.400)"),
            "icon": "fa-th-large",
            "method": "action_pmk_add_zk_wizard",
        })
        return items

    def action_pmk_add_zk_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Закладные изделия МН"),
            "res_model": "pmk.zk.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def _pmk_fill_spec_product_details(self, spec, line, product):
        """Автозаполнение спецификации металла в расчёте при «Создать → Расчёт»
        для строк с закладными изделиями МН (серия 1.400)."""
        if super()._pmk_fill_spec_product_details(spec, line, product):
            return True
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        tmpl = line.product_template_id or line.product_id.product_tmpl_id
        low = (line.name or "").strip().lower()
        if not ((zk_tmpl and tmpl == zk_tmpl) or low.startswith("закладная деталь")):
            return False
        parsed = _parse_invoice_line_name(line.name)
        if not parsed or not parsed.get("mark"):
            cleaned = re.sub(r"^Закладн\w*\s+детал\w*\s+", "", (line.name or "").strip(), flags=re.I)
            cleaned = re.sub(r"\(сери[^)]*\)", "", cleaned, flags=re.I).strip(" ,;.")
            parsed = _parse_zk_for_invoice(cleaned)
        if not parsed or parsed.get("error") or not parsed.get("mark"):
            return False
        mark = parsed["mark"]
        series = parsed.get("series") or catalog.series_of(mark)
        calc_length = parsed.get("calc_length") or parsed.get("length") or (1000.0 if catalog.is_pogon(mark) else 0.0)
        M, ms, _why = catalog.model(series, mark, calc_length)
        if not M:
            return False
        comp = catalog.composition(M, ms)
        if not comp:
            return False

        Sheet = self.env["pmk.metal.sheet"]
        Profile = self.env["pmk.metal.profile"]
        grade_name = (line.pmk_zk_steel_grade_id.name if line.pmk_zk_steel_grade_id else "") or "Ст3сп"
        rebar_grade = (line.pmk_zk_rebar_grade_id.name if line.pmk_zk_rebar_grade_id else "") or "А500С"
        details = []
        for part in comp:
            kind = part.get("kind")
            pname = (part.get("name") or "").strip()
            pqty = part.get("qty") or 1
            if kind == "sheet":
                thick = float(part.get("thickness") or 0.0)
                if not thick or not Sheet.search([("sheet_type", "=", "Гладкий"), ("thickness_mm", "=", thick)], limit=1):
                    continue
                m_dim = re.search(r"[—\-]\s*\d+(?:[.,]\d+)?\s*[×xх]\s*(\d+(?:[.,]\d+)?)\s*[×xх]\s*(\d+(?:[.,]\d+)?)", pname)
                if m_dim:
                    details.append({
                        "name": pname,
                        "kind": "sheet",
                        "thickness": thick,
                        "a": float(m_dim.group(1).replace(",", ".")),
                        "b": float(m_dim.group(2).replace(",", ".")),
                        "qty": pqty,
                        "grade": grade_name,
                    })
                else:
                    details.append({
                        "name": pname,
                        "kind": "mass",
                        "thickness": thick,
                        "mass": float(part.get("mass") or 0.0),
                        "qty": pqty,
                        "grade": grade_name,
                    })
            elif kind == "angle":
                ptype = part.get("profile_type") or "Уголок равнополочный"
                sz = part.get("size") or ""
                prof = Profile.search(
                    [("profile_type", "=", ptype), ("size_label", "in", [sz, sz.replace("x", "х")])], limit=1
                )
                if not prof:
                    continue
                details.append({
                    "name": pname,
                    "kind": "linear",
                    "profile_type": ptype,
                    "size": prof.size_label,
                    "length": float(part.get("length") or 0.0),
                    "qty": pqty,
                    "grade": grade_name,
                })
            elif kind == "rebar":
                d_str = "d%g" % float(part.get("d") or 0)
                if not Profile.search([("profile_type", "=", "Арматура"), ("size_label", "=", d_str)], limit=1):
                    continue
                m_len = re.search(r"L\s*=\s*(\d+(?:[.,]\d+)?)", pname, re.I)
                length_mm = float(m_len.group(1).replace(",", ".")) if m_len else float(part.get("length") or 0.0)
                details.append({
                    "name": pname,
                    "kind": "linear",
                    "profile_type": "Арматура",
                    "size": d_str,
                    "length": length_mm,
                    "qty": pqty,
                    **({"grade": rebar_grade} if rebar_grade else {}),
                })
            else:
                details.append({
                    "name": pname,
                    "kind": "fastener",
                    "type": "other",
                    "label": pname,
                    "weight": float(part.get("mass") or 0.0),
                    "qty": pqty,
                    "price_unit": 0.0,
                })
        if not details:
            return False
        qty = max(1, int(round(line.product_uom_qty or 1)))
        spec._pmk_konstr_put(line.name or product.name, qty, line.price_unit, details, product=product)
        return True


class SaleOrderLineZkPicker(models.Model):
    _inherit = "sale.order.line"

    pmk_zk_unit_weight_kg = fields.Float("Вес 1 шт закладной, кг", digits=(10, 3))
    pmk_zk_steel_grade_id = fields.Many2one("pmk.metal.grade", string="Марка листа (закладная)")
    pmk_zk_rebar_grade_id = fields.Many2one("pmk.metal.grade", string="Марка арматуры (закладная)")

    @api.depends("pmk_zk_unit_weight_kg", "name")
    def _compute_pmk_unit_weight_kg(self):
        super()._compute_pmk_unit_weight_kg()
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        for line in self:
            if line.display_type or line.is_downpayment or (line.pmk_unit_weight_kg or 0.0) > 0:
                continue
            w = float(line.pmk_zk_unit_weight_kg or 0.0)
            if not w and zk_tmpl and line.name:
                tmpl_id = line.product_template_id.id or line.product_id.product_tmpl_id.id
                if tmpl_id == zk_tmpl.id:
                    s = line.name.strip()
                    if s.startswith("Закладная деталь "):
                        s = s[len("Закладная деталь "):]
                    s = re.sub(r"\s*\(серия[^)]*\)", "", s).strip()
                    s = re.sub(r"L\s*=\s*(\d+(?:[.,]\d+)?)\s*мм", r"L\1", s, flags=re.I)
                    res = _parse_zk_for_invoice(s)
                    if not res.get("error"):
                        M, ms, _why = catalog.model(res["series"], res["mark"], res.get("calc_length") or 0.0)
                        if M:
                            w = float(catalog.summary(M, ms).get("mass") or 0.0)
            if w > 0:
                line.pmk_unit_weight_kg = round(w, 2)

    def _pmk_try_expand_zk_text(self, text):
        src = (text or "").strip()
        if not src or src.startswith("Закладная деталь "):
            return None
        res = _parse_zk_for_invoice(src)
        if res.get("error"):
            return None
        mark = res["mark"]
        series = res["series"]
        length = res.get("length") or 0.0
        calc_length = res.get("calc_length") or 0.0
        M, _ms, why = catalog.model(series, mark, calc_length)
        if not M:
            return None
        info_s = catalog.summary(M, _ms)
        return {
            "name": _zk_invoice_name(mark, series, length),
            "qty": res.get("qty"),
            "uom": res.get("uom") or "pcs",
            "mass_one": round(float(info_s.get("mass") or 0.0), 3),
        }

    def _pmk_apply_zk_expansion(self, info, drop_temp_tmpl=None):
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        self.name = info["name"]
        if zk_tmpl:
            self.product_template_id = zk_tmpl
            self.product_id = zk_tmpl.product_variant_id
        if info.get("uom") == "m":
            uom_m = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)
            if uom_m:
                self.product_uom_id = uom_m
        if info.get("qty"):
            self.product_uom_qty = info["qty"]
        if info.get("mass_one"):
            self.pmk_zk_unit_weight_kg = info["mass_one"]
        if drop_temp_tmpl and drop_temp_tmpl.id and (not zk_tmpl or drop_temp_tmpl.id != zk_tmpl.id):
            custom_cat = self.env.ref("pmk_orders.product_categ_custom", raise_if_not_found=False)
            is_temp_custom = (
                (custom_cat and drop_temp_tmpl.categ_id == custom_cat)
                or (drop_temp_tmpl.categ_id and (drop_temp_tmpl.categ_id.name or "").strip().lower() == "индивидуальные")
            )
            if is_temp_custom and not drop_temp_tmpl.list_price:
                used = self.env["sale.order.line"].sudo().search_count([
                    ("product_template_id", "=", drop_temp_tmpl.id),
                ])
                if not used:
                    drop_temp_tmpl.sudo().write({"active": False})

    @api.onchange("product_template_id")
    def _onchange_pmk_zk_quick_product(self):
        if self.pmk_from_spec or self.display_type or not self.product_template_id:
            return
        tmpl = self.product_template_id
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        if zk_tmpl and tmpl.id == zk_tmpl.id:
            return
        info = self._pmk_try_expand_zk_text(tmpl.name)
        if info:
            self._pmk_apply_zk_expansion(info, drop_temp_tmpl=tmpl)

    @api.onchange("name")
    def _onchange_pmk_zk_quick_name(self):
        if self.pmk_from_spec or self.display_type or not self.name:
            return
        info = self._pmk_try_expand_zk_text(self.name)
        if info:
            self._pmk_apply_zk_expansion(info)

    @api.depends("product_id")
    def _compute_name(self):
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        keep = self.filtered(
            lambda l: zk_tmpl
            and (l.product_id.product_tmpl_id == zk_tmpl or l.product_template_id == zk_tmpl)
            and l.name and l.name.startswith("Закладная деталь ")
        )
        super(SaleOrderLineZkPicker, self - keep)._compute_name()

    def _pmk_is_zk_1400_line(self):
        """Строка относится к типовым закладным серии 1.400, если товар —
        «Закладное изделие (серия 1.400)» и в тексте распознана типовая марка
        (либо это свежая ручная строка с базовым именем шаблона без расчёта)."""
        self.ensure_one()
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        if not zk_tmpl or (
            self.product_template_id != zk_tmpl
            and self.product_id.product_tmpl_id != zk_tmpl
        ):
            return False, {}
        parsed = _parse_invoice_line_name(self.name)
        if parsed.get("mark"):
            return True, parsed
        raw = (self.name or "").strip()
        if not self.pmk_from_spec and (not raw or raw == (zk_tmpl.name or "").strip()):
            return True, {}
        return False, {}

    def _compute_pmk_has_picker(self):
        super()._compute_pmk_has_picker()
        zk_tmpl = self.env.ref("pmk_zakladnye.product_zk_typical", raise_if_not_found=False)
        if not zk_tmpl:
            return
        for line in self:
            is_zk, _ = line._pmk_is_zk_1400_line()
            if is_zk:
                line.pmk_has_picker = True

    def action_pmk_open_line_picker(self):
        self.ensure_one()
        is_zk, parsed = self._pmk_is_zk_1400_line()
        if is_zk:
            uom_m = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)
            ctx = {
                "default_order_id": self.order_id.id,
                "default_line_id": self.id,
                "default_mode": "single",
                "default_qty": self.product_uom_qty or 1.0,
                "default_price_unit": self.price_unit or 0.0,
                "default_uom_mode": "m" if (uom_m and self.product_uom_id == uom_m) else "pcs",
            }
            if self.pmk_zk_steel_grade_id:
                ctx["default_steel_grade_id"] = self.pmk_zk_steel_grade_id.id
            if self.pmk_zk_rebar_grade_id:
                ctx["default_rebar_grade_id"] = self.pmk_zk_rebar_grade_id.id
            if parsed.get("mark"):
                ctx["default_mark"] = parsed["mark"]
            if parsed.get("length"):
                ctx["default_length"] = parsed["length"]
                ctx["default_uom_mode"] = "pcs"
            return {
                "type": "ir.actions.act_window",
                "name": _("Параметры закладной МН"),
                "res_model": "pmk.zk.invoice.wizard",
                "view_mode": "form",
                "views": [[False, "form"]],
                "target": "new",
                "context": ctx,
            }
        return super().action_pmk_open_line_picker()
