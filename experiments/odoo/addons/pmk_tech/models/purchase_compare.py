# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models
from odoo.exceptions import UserError

CHANNELS = [
    ("mail", "Почта"),
    ("whatsapp", "WhatsApp"),
    ("max", "Max"),
    ("telegram", "Telegram"),
    ("phone", "Телефон"),
]

QUOTE_STATES = [
    ("waiting", "Ждём счёт"),
    ("parsing", "Распознаётся AI"),
    ("received", "Счёт получен"),
    ("error", "Ошибка распознавания"),
]


def _norm_tokens(text):
    if not text:
        return set()
    s = text.lower().replace("ё", "е").replace(",", ".")
    return set(re.findall(r"[a-zа-я0-9]+(?:\.[0-9]+)?", s))


# 4 единые закупочные группы (и для пилюль сверху, и для разделов таблицы снизу)
PROCUREMENT_GROUPS = [
    ("Лист г/к, х/к", ("Лист",)),
    ("Тонкий лист (оцинковка и окрашенный)", ("Тонкий лист с покрытием",)),
    ("Металлопрокат", ("Сортовой прокат", "Фасонный прокат", "Трубы")),
    ("Метизы", ("Метизы",)),
]
PROCUREMENT_GROUP_CATS = dict(PROCUREMENT_GROUPS)
PROCUREMENT_GROUP_ORDER = [g[0] for g in PROCUREMENT_GROUPS]


def _guess_supply_category(name, fmt=""):
    """Определяет закупочную группу (1 из 4) по наименованию и формату строки."""
    s = f"{name or ''} {fmt or ''}".lower().replace("ё", "е")
    if any(k in s for k in ("заклеп", "болт", "гайк", "шайб", "саморез", "шпильк", "анкер", "винт", "крепеж", "метиз")):
        return "Метизы"
    if any(k in s for k in ("оцинк", "окрашен", "ral", "полиэст", "бухта", "рулон", "профлист", "0.45", "0,45", "0.5 ", "0,5 ", "0.55", "0.65", "0,65", "0.7 ")):
        return "Тонкий лист (оцинковка и окрашенный)"
    if "лист" in s or "пластин" in s:
        return "Лист г/к, х/к"
    if any(k in s for k in ("труб", "швеллер", "двутавр", "балка", "уголок", "арматур", "круг", "полос", "квадрат", "шестигран", "пруток")):
        return "Металлопрокат"
    return "Лист г/к, х/к"


def _sup_matches_group(sup_cats, group_name):
    wanted = set(PROCUREMENT_GROUP_CATS.get(group_name, (group_name,)))
    return bool(set(sup_cats or ()) & wanted)


class PmkPoQuote(models.Model):
    _name = "pmk.po.quote"
    _description = "Предложение / счёт поставщика к заявке на металл"
    _order = "id asc"

    order_id = fields.Many2one(
        "purchase.order",
        string="Заявка на металл",
        required=True,
        ondelete="cascade",
        index=True,
    )
    partner_id = fields.Many2one("res.partner", string="Поставщик", required=True)
    channel = fields.Selection(CHANNELS, string="Канал", default="mail", required=True)
    state = fields.Selection(QUOTE_STATES, string="Состояние", default="waiting", required=True)
    supplier_invoice_id = fields.Many2one(
        "pmk.supplier.invoice",
        string="Распознанный счёт",
        ondelete="set null",
    )
    file = fields.Binary(string="Файл счёта", attachment=True)
    file_name = fields.Char(string="Имя файла")
    lead_note = fields.Char(string="Условия / срок")
    extra_services_total = fields.Float(string="Доп. услуги (доставка, резка)", digits=(14, 2))
    extra_services_note = fields.Char(string="Состав доп. услуг")
    error_text = fields.Char(string="Ошибка")
    line_ids = fields.One2many("pmk.po.quote.line", "quote_id", string="Цены по позициям")

    def _sync_from_supplier_invoice(self):
        """Подтягивает распознанные строки из pmk.supplier.invoice в ячейки матрицы."""
        for quote in self:
            inv = quote.supplier_invoice_id
            if not inv:
                continue
            if inv.state == "error":
                quote.write({"state": "error", "error_text": (inv.error or "Ошибка AI")[:200]})
                continue
            if inv.state not in ("review", "ready", "applied"):
                continue
            # Если AI определил настоящего поставщика по ИНН из счёта — ставим его в колонку!
            if inv.partner_id and inv.partner_id != quote.partner_id:
                same_sup_quote = quote.order_id.pmk_quote_ids.filtered(
                    lambda q: q.id != quote.id and q.partner_id == inv.partner_id
                )[:1]
                if same_sup_quote:
                    # Переносим ссылку на счёт в существующую колонку этого поставщика, а лишнюю удаляем
                    same_sup_quote.write({
                        "supplier_invoice_id": inv.id,
                        "file": quote.file or same_sup_quote.file,
                        "file_name": quote.file_name or inv.file_name or inv.display_name,
                        "state": "parsing",
                    })
                    quote.unlink()
                    same_sup_quote._sync_from_supplier_invoice()
                    continue
                quote.partner_id = inv.partner_id
            po_lines = quote.order_id.order_line.filtered(lambda l: not l.display_type)
            inv_lines = inv.line_ids.filtered(lambda il: il.kind != "service")
            existing_by_po = {ql.po_line_id.id: ql for ql in quote.line_ids}
            matched_inv_ids = set()

            for po_line in po_lines:
                matched = None
                # 1. Точное совпадение product_id
                if po_line.product_id:
                    matched = inv_lines.filtered(lambda il: il.product_id == po_line.product_id)[:1]
                # 2. Совпадение product_tmpl_id
                if not matched and po_line.product_id:
                    tmpl = po_line.product_id.product_tmpl_id
                    matched = inv_lines.filtered(lambda il: il.product_tmpl_id == tmpl)[:1]
                # 3. Нечёткое совпадение по ключевым токенам (толщина/размер/тип)
                if not matched:
                    po_tok = _norm_tokens(f"{po_line.product_id.name or ''} {po_line.pmk_format or ''}")
                    best_score = 0
                    for il in inv_lines:
                        il_tok = _norm_tokens(f"{il.name or ''} {il.catalog_name or ''}")
                        common = len(po_tok & il_tok)
                        if common >= 3 and common > best_score:
                            best_score = common
                            matched = il

                if not matched:
                    continue
                matched_inv_ids.add(matched.id)

                qty = po_line.product_qty or 1.0
                if matched.amount and matched.qty and abs(matched.qty - qty) < 0.05:
                    total = float(matched.amount)
                    unit_p = total / qty
                elif matched.price and matched.unit and matched.unit.lower().strip() in ("шт", "л", "лист", "м", "пм"):
                    unit_p = float(matched.price)
                    total = unit_p * qty
                else:
                    total = float(matched.amount or 0.0)
                    unit_p = total / qty if qty else 0.0

                # Проверяем, отличается ли формат (например, 1500x6000 вместо 1500x3000)
                offered_fmt = ""
                offered_qty = 0.0
                fmt_m = re.search(r"(\d{3,4})\s*[xх×*]\s*(\d{3,4})", (matched.name or ""))
                if fmt_m:
                    inv_fmt = f"{fmt_m.group(1)}×{fmt_m.group(2)}"
                    if inv_fmt and inv_fmt not in (po_line.pmk_format or "").replace("x", "×").replace("х", "×"):
                        offered_fmt = inv_fmt
                        offered_qty = float(matched.qty or 0.0)

                note = (matched.note or "из счёта AI")[:80]
                vals = {
                    "price_unit": round(unit_p, 2),
                    "price_total": round(total, 2),
                    "note": note,
                    "offered_format": offered_fmt,
                    "offered_qty": offered_qty,
                }
                if po_line.id in existing_by_po:
                    ex = existing_by_po[po_line.id]
                    if not ex.initial_price_total and ex.price_total > 0:
                        vals["initial_price_total"] = ex.price_total
                    ex.write(vals)
                else:
                    self.env["pmk.po.quote.line"].create({
                        "quote_id": quote.id,
                        "po_line_id": po_line.id,
                        "initial_price_total": round(total, 2),
                        **vals,
                    })

            # Доп. услуги из счёта (резка, доставка, упаковка)
            svc_lines = inv.line_ids.filtered(lambda il: il.kind == "service" and (il.amount or 0) > 0)
            svc_total = round(sum(svc_lines.mapped("amount")), 2) if svc_lines else quote.extra_services_total
            svc_note = " · ".join(
                (il.name or "").strip()[:35] for il in svc_lines[:3] if (il.name or "").strip()
            ) if svc_lines else (quote.extra_services_note or "")

            quote.write({
                "state": "received",
                "file_name": quote.file_name or inv.file_name or inv.display_name,
                "extra_services_total": svc_total,
                "extra_services_note": svc_note[:160],
                "error_text": False,
            })


class PmkPoQuoteLine(models.Model):
    _name = "pmk.po.quote.line"
    _description = "Цена поставщика по строке заявки"
    _order = "id asc"

    quote_id = fields.Many2one("pmk.po.quote", string="Предложение", required=True, ondelete="cascade", index=True)
    po_line_id = fields.Many2one("purchase.order.line", string="Строка заявки", required=True, ondelete="cascade", index=True)
    price_unit = fields.Float(string="Цена за ед.", digits=(14, 2))
    price_total = fields.Float(string="Сумма", digits=(14, 2))
    initial_price_total = fields.Float(string="Первая цена до торга", digits=(14, 2))
    offered_format = fields.Char(string="Формат поставщика")
    offered_qty = fields.Float(string="Кол-во поставщика", digits=(14, 3))
    note = fields.Char(string="Пометка")
    is_warning = fields.Boolean(string="Предупреждение")
    is_selected = fields.Boolean(string="Выбрано", default=False)


DEFAULT_TPL_RFQ = (
    "Добрый день!\n"
    "Просим выставить счёт и уточнить наличие/сроки (заявка {po_name}):\n\n"
    "{items}\n\n"
    "С уважением, ПМК Парк"
)

DEFAULT_TPL_NEGOTIATE = (
    "Добрый день!\n"
    "По заявке {po_name} сравнили предложения — по позициям ниже у конкурентов есть цена дешевле:\n\n"
    "{items}\n\n"
    "Сможете перебить цену? Готовы оперативно согласовать и оплатить счёт.\n\n"
    "С уважением, ПМК Парк"
)


class PurchaseOrderCompare(models.Model):
    _inherit = "purchase.order"

    pmk_quote_ids = fields.One2many("pmk.po.quote", "order_id", string="Предложения поставщиков")
    pmk_quote_count = fields.Integer(compute="_compute_pmk_quote_count")
    pmk_cat_suppliers_json = fields.Text(
        string="Поставщики по категориям (JSON)",
        copy=False,
    )
    pmk_parent_request_id = fields.Many2one(
        "purchase.order",
        string="Заявка на металл",
        index=True,
        copy=False,
        help="Родительская заявка на металл, из которой оформлен этот заказ поставщику.",
    )

    @api.depends("pmk_quote_ids")
    def _compute_pmk_quote_count(self):
        for po in self:
            po.pmk_quote_count = len(po.pmk_quote_ids)

    def _serialize_partner_rating(self, partner):
        return {
            "rating": round(partner.pmk_supplier_rating or 0.0, 1),
            "rating_label": partner.pmk_supplier_rating_label or "—",
            "warehouse": partner.pmk_warehouse_type or "",
            "distance": int(partner.pmk_distance_score) if partner.pmk_distance_score else 0,
            "loading": int(partner.pmk_loading_score) if partner.pmk_loading_score else 0,
            "deferral_days": partner.pmk_deferral_days or 0,
            "loyalty": int(partner.pmk_loyalty_score) if partner.pmk_loyalty_score else 0,
        }

    def pmk_compare_get_data(self):
        """Возвращает полный снимок сравнительной матрицы для Owl-виджета."""
        self.ensure_one()
        # Сначала синхронизируем все предложения, которые ждали AI-распознавания
        parsing_quotes = self.pmk_quote_ids.filtered(lambda q: q.state == "parsing" and q.supplier_invoice_id)
        if parsing_quotes:
            parsing_quotes._sync_from_supplier_invoice()

        po_lines = self.order_line.filtered(lambda l: not l.display_type)
        # Для заявок на снабжение: определяем группу и поставщика по разделам (line_section) или прайсу товара
        supply_cat_by_line = {}
        supply_partner_by_cat = {}
        supply_partners = self.env["res.partner"].sudo()
        if self.pmk_is_supply:
            Partner = self.env["res.partner"].sudo()
            cur_sec = ""
            cur_partner = Partner
            for ol in self.order_line.sorted("sequence"):
                if ol.display_type == "line_section":
                    cur_sec = (ol.name or "").strip()
                    cur_partner = Partner.search([("name", "=", cur_sec)], limit=1) if cur_sec else Partner
                    if not cur_partner and cur_sec:
                        cur_partner = Partner.search([("name", "ilike", cur_sec)], limit=1)
                    continue
                if ol.display_type:
                    continue
                p = cur_partner
                if not p and ol.product_id and ol.product_id.seller_ids:
                    p = ol.product_id.seller_ids[:1].partner_id
                if not p and self.partner_id and not self.pmk_no_supplier:
                    p = self.partner_id
                cat_lbl = (p.name if p else cur_sec) or "Снабжение"
                supply_cat_by_line[ol.id] = cat_lbl
                if p:
                    supply_partner_by_cat.setdefault(cat_lbl, p)
                    supply_partners |= p
        # Свои остатки и обрезки (свободные или уже зарезервированные под эту заявку)
        tmpl_ids = [l.product_id.product_tmpl_id.id for l in po_lines if l.product_id]
        stock_by_tmpl = {}
        if tmpl_ids and "pmk.metal.stock" in self.env:
            stocks = self.env["pmk.metal.stock"].search([
                ("product_tmpl_id", "in", tmpl_ids),
                "|",
                ("state", "=", "available"),
                ("reserved_po_id", "=", self.id),
            ])
            for st in stocks:
                stock_by_tmpl.setdefault(st.product_tmpl_id.id, []).append(st)

        lines_out = []
        for l in po_lines:
            qty = l.product_qty or 0.0
            tmpl_id = l.product_id.product_tmpl_id.id if l.product_id else False
            matched_stocks = stock_by_tmpl.get(tmpl_id, []) if tmpl_id else []
            stock_out = []
            reserved_qty = 0.0
            for st in matched_stocks:
                is_res_here = (st.state == "reserved" and st.reserved_po_line_id.id == l.id)
                if is_res_here:
                    reserved_qty += st.qty or 0.0
                if st.state == "available" or is_res_here:
                    stock_out.append({
                        "id": st.id,
                        "kind_label": "Обрезок" if st.stock_kind == "remnant" else "Склад",
                        "dimensions": st.dimensions or "",
                        "qty": st.qty or 0.0,
                        "uom": st.uom_id.name if st.uom_id else (l.product_uom_id.name if l.product_uom_id else "шт"),
                        "location": st.location_note or "",
                        "is_reserved": is_res_here,
                    })
            buy_qty = max(0.0, round(qty - reserved_qty, 3))
            mat_name = l.product_id.name if l.product_id else (l.name or "")
            mat_fmt = l.pmk_format or ""
            lines_out.append({
                "id": l.id,
                "name": mat_name,
                "format": mat_fmt,
                "category": (
                    supply_cat_by_line.get(l.id, "Снабжение")
                    if self.pmk_is_supply
                    else _guess_supply_category(mat_name, mat_fmt)
                ),
                "qty": qty,
                "reserved_qty": reserved_qty,
                "buy_qty": buy_qty,
                "uom": l.product_uom_id.name if l.product_uom_id else "шт",
                "weight_kg": round(l.pmk_weight_kg or 0.0, 1),
                "plan_total": round(l.price_total or 0.0, 2),
                "stock_items": stock_out,
            })

        quotes_out = []
        has_parsing = False
        chan_dict = dict(CHANNELS)
        for q in self.pmk_quote_ids:
            if q.state == "parsing":
                has_parsing = True
            cells = {}
            for ql in q.line_ids:
                cells[str(ql.po_line_id.id)] = {
                    "id": ql.id,
                    "price_unit": round(ql.price_unit or 0.0, 2),
                    "price_total": round(ql.price_total or 0.0, 2),
                    "initial_price_total": round(ql.initial_price_total or 0.0, 2),
                    "offered_format": ql.offered_format or "",
                    "offered_qty": round(ql.offered_qty or 0.0, 3),
                    "note": ql.note or "",
                    "is_warning": bool(ql.is_warning or ql.offered_format),
                    "is_selected": bool(ql.is_selected),
                }
            # Несовпавшие строки из AI-счёта + статус авто-обновления базы цен
            unmatched_lines = []
            inv_total_lines = 0
            price_sync_state = ""
            price_warn_count = 0
            if q.supplier_invoice_id and q.supplier_invoice_id.state in ("review", "ready", "applied"):
                inv = q.supplier_invoice_id
                inv_lines = inv.line_ids
                inv_total_lines = len(inv_lines)
                warn_lines = inv_lines.filtered(lambda il: il.kind == "metal" and (il.warning or il.match_state != "matched"))
                price_warn_count = len(warn_lines)
                if inv.state == "applied" and not price_warn_count:
                    price_sync_state = "applied"
                elif price_warn_count:
                    price_sync_state = "warn"
                matched_prod_ids = {ql.po_line_id.product_id.id for ql in q.line_ids if ql.po_line_id.product_id}
                for il in inv_lines:
                    if il.product_id and il.product_id.id in matched_prod_ids:
                        continue
                    unmatched_lines.append({
                        "name": il.name or "",
                        "qty": round(il.qty or 0.0, 3),
                        "unit": il.unit or "",
                        "price": round(il.price or 0.0, 2),
                        "amount": round(il.amount or 0.0, 2),
                        "warning": il.warning or "",
                    })
            quotes_out.append({
                "id": q.id,
                "partner_id": q.partner_id.id,
                "partner_name": q.partner_id.name,
                "channel": q.channel,
                "channel_label": chan_dict.get(q.channel, q.channel),
                "state": q.state,
                "file_name": q.file_name or "",
                "has_file": bool(q.file or (q.supplier_invoice_id and self._pmk_get_quote_attachment(q)[0])),
                "attachment_id": self._pmk_get_quote_attachment_id(q),
                "file_url": self._pmk_get_quote_file_url(q),
                "invoice_id": q.supplier_invoice_id.id if q.supplier_invoice_id else False,
                "invoice_name": q.supplier_invoice_id.name if q.supplier_invoice_id else "",
                "invoice_number": (q.supplier_invoice_id.number or "").strip() if q.supplier_invoice_id else "",
                "inv_total_lines": inv_total_lines,
                "price_sync_state": price_sync_state,
                "price_warn_count": price_warn_count,
                "extra_services_total": round(q.extra_services_total or 0.0, 2),
                "extra_services_note": q.extra_services_note or "",
                "unmatched_lines": unmatched_lines,
                "error_text": q.error_text or "",
                "crit": self._serialize_partner_rating(q.partner_id),
                "cells": cells,
            })

        # Список поставщиков для быстрого добавления и умной рассылки по категориям
        suppliers = self.env["res.partner"].search(
            [
                ("is_company", "=", True),
                "|",
                ("supplier_rank", ">", 0),
                ("pmk_supply_ids", "!=", False),
            ],
            order="pmk_supplier_rating desc, supplier_rank desc, name asc",
            limit=120,
        )
        if supply_partners:
            suppliers = (supply_partners | suppliers)
        sup_list = [
            {
                "id": s.id,
                "name": s.name,
                "phone": s.phone or "",
                "email": s.pmk_price_email or s.email or "",
                "channel": s.pmk_preferred_channel or "mail",
                "supply_cats": [c.name for c in s.pmk_supply_ids],
                "rating": round(s.pmk_supplier_rating or 0.0, 1),
                "rating_label": s.pmk_supplier_rating_label or "—",
                "in_mailing": bool(s.pmk_price_mailing),
            }
            for s in suppliers
        ]

        # Загружаем или автоинициализируем выбранных поставщиков по категориям (пилюли на 1-й вкладке)
        import json as _json
        saved_cat_map = {}
        if self.pmk_cat_suppliers_json:
            try:
                saved_cat_map = _json.loads(self.pmk_cat_suppliers_json) or {}
            except Exception:
                saved_cat_map = {}

        needed_cats = list(dict.fromkeys(l["category"] for l in lines_out if l["buy_qty"] > 0))
        cat_suppliers = {}
        sup_by_id = {s["id"]: s for s in sup_list}

        for cat in needed_cats:
            if cat in saved_cat_map and isinstance(saved_cat_map[cat], list):
                cat_suppliers[cat] = [int(sid) for sid in saved_cat_map[cat] if int(sid) in sup_by_id]
            elif self.pmk_is_supply:
                p = supply_partner_by_cat.get(cat)
                cat_suppliers[cat] = [p.id] if (p and p.id in sup_by_id) else []
            else:
                # Автоподбор приоритетных (в рассылке или с оценкой ★, до 5 шт.)
                prio = [
                    s for s in sup_list
                    if _sup_matches_group(s["supply_cats"], cat) and (s["in_mailing"] or s["rating"] > 0)
                ]
                if not prio:
                    prio = [s for s in sup_list if _sup_matches_group(s["supply_cats"], cat)]
                cat_suppliers[cat] = [s["id"] for s in prio[:5]]

        # Уникальные поставщики по всем категориям (без обрезки до 4!)
        suggested_ids = []
        for cat in needed_cats:
            for sid in cat_suppliers.get(cat, []):
                if sid not in suggested_ids:
                    suggested_ids.append(sid)

        # Недавние распознанные счета поставщиков (можно привязать в 1 клик)
        inv_list = []
        if "pmk.supplier.invoice" in self.env:
            invs = self.env["pmk.supplier.invoice"].search(
                [("state", "in", ("review", "ready", "applied"))],
                order="id desc",
                limit=30,
            )
            inv_list = [
                {
                    "id": i.id,
                    "label": f"{i.display_name} ({len(i.line_ids)} поз., {round(i.amount_total or 0)} ₽)",
                    "partner_id": i.partner_id.id if i.partner_id else False,
                }
                for i in invs
            ]

        # Форматы листов из справочника единиц измерения (uom.uom)
        sheet_uoms = self.env["uom.uom"].sudo().search([("name", "ilike", "Лист ")], order="id asc")
        sheet_formats = []
        for u in sheet_uoms:
            lbl = (u.name or "").replace("Лист ", "").strip()
            if lbl and lbl not in sheet_formats:
                sheet_formats.append(lbl)
        for fallback in ("1250×2500", "1500×3000", "1500×6000", "2000×6000", "Бухта 1250"):
            if fallback not in sheet_formats:
                sheet_formats.append(fallback)

        ICP = self.env["ir.config_parameter"].sudo()
        templates = {
            "rfq": ICP.get_param("pmk_tech.tpl_rfq") or DEFAULT_TPL_RFQ,
            "negotiate": ICP.get_param("pmk_tech.tpl_negotiate") or DEFAULT_TPL_NEGOTIATE,
        }

        return {
            "po_id": self.id,
            "po_name": self.name,
            "has_parsing": has_parsing,
            "lines": lines_out,
            "quotes": quotes_out,
            "suppliers": sup_list,
            "needed_cats": needed_cats,
            "cat_suppliers": cat_suppliers,
            "suggested_supplier_ids": suggested_ids,
            "recent_invoices": inv_list,
            "sheet_formats": sheet_formats,
            "linear_formats": ["Хлыст 6 м", "Хлыст 11,7 м", "Хлыст 12 м"],
            "templates": templates,
        }

    def _pmk_get_quote_file_url(self, quote):
        """Прямая ссылка на оригинальный файл счёта (PDF/Excel/фото) без перехода во внутреннюю форму."""
        from urllib.parse import quote as url_quote
        fname = url_quote(quote.file_name or "invoice.pdf")
        if quote.file:
            return f"/web/content/pmk.po.quote/{quote.id}/file/{fname}"
        inv = quote.supplier_invoice_id
        if inv and getattr(inv, "file", False):
            inv_fname = url_quote(inv.file_name or quote.file_name or "invoice.pdf")
            return f"/web/content/pmk.supplier.invoice/{inv.id}/file/{inv_fname}"
        att_id = self._pmk_get_quote_attachment_id(quote)
        if att_id:
            return f"/web/content/{att_id}/{fname}"
        return ""

    def _pmk_get_quote_attachment_id(self, quote):
        """Возвращает id ir.attachment оригинального файла счёта (учитывая res_field='file'!)."""
        Att = self.env["ir.attachment"].sudo()
        if quote.file:
            att = Att.search([
                ("res_model", "=", "pmk.po.quote"),
                ("res_id", "=", quote.id),
                ("res_field", "=", "file"),
            ], order="id desc", limit=1)
            if att:
                return att.id
        inv = quote.supplier_invoice_id
        if inv:
            att = Att.search([
                ("res_model", "=", "pmk.supplier.invoice"),
                ("res_id", "=", inv.id),
                ("res_field", "=", "file"),
            ], order="id desc", limit=1)
            if not att:
                att = Att.search([
                    ("res_model", "=", "pmk.supplier.invoice"),
                    ("res_id", "=", inv.id),
                    ("type", "=", "binary"),
                ], order="id desc", limit=1)
            if att:
                return att.id
        return False

    def _pmk_get_quote_attachment(self, quote):
        """Возвращает (datas_b64, filename) оригинального счёта поставщика из quote.file или pmk.supplier.invoice."""
        if quote.file:
            return quote.file, (quote.file_name or f"Счёт_{quote.partner_id.name}.pdf")
        inv = quote.supplier_invoice_id
        if inv:
            if getattr(inv, "file", False):
                return inv.file, (inv.file_name or quote.file_name or f"Счёт_{quote.partner_id.name}.pdf")
            att_id = self._pmk_get_quote_attachment_id(quote)
            if att_id:
                att = self.env["ir.attachment"].sudo().browse(att_id)
                if att.datas:
                    return att.datas, (att.name or inv.file_name or f"Счёт_{quote.partner_id.name}.pdf")
        return False, ""

    @api.model
    def pmk_rfq_save_template(self, key, text):
        """Сохраняет редактируемый шаблон сообщения (rfq / negotiate) для менеджеров."""
        if key not in ("rfq", "negotiate"):
            return False
        val = (text or "").strip()
        if not val:
            return False
        self.env["ir.config_parameter"].sudo().set_param(f"pmk_tech.tpl_{key}", val)
        return True

    def pmk_compare_save_cat_suppliers(self, cat_map):
        """Сохраняет выбранные пилюли поставщиков по категориям на заявке."""
        self.ensure_one()
        import json as _json
        clean = {}
        for cat, sids in (cat_map or {}).items():
            clean[str(cat)] = list(dict.fromkeys(int(x) for x in (sids or [])))
        self.pmk_cat_suppliers_json = _json.dumps(clean, ensure_ascii=False)
        return self.pmk_compare_get_data()

    def pmk_compare_add_supplier(self, partner_id, channel="mail"):
        self.ensure_one()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not partner:
            raise UserError("Поставщик не найден.")
        existing = self.pmk_quote_ids.filtered(lambda q: q.partner_id == partner)
        if existing:
            return self.pmk_compare_get_data()

        quote = self.env["pmk.po.quote"].create({
            "order_id": self.id,
            "partner_id": partner.id,
            "channel": channel or "mail",
            "state": "waiting",
        })
        # Если у поставщика есть актуальные цены в product.supplierinfo — подтянем как ориентир
        po_lines = self.order_line.filtered(lambda l: not l.display_type and l.product_id)
        for po_line in po_lines:
            si = self.env["product.supplierinfo"].search(
                [
                    ("partner_id", "=", partner.id),
                    ("product_tmpl_id", "=", po_line.product_id.product_tmpl_id.id),
                    ("price", ">", 0),
                ],
                order="date_start desc, id desc",
                limit=1,
            )
            if si:
                qty = po_line.product_qty or 1.0
                # Цена в прайсе может быть за т/м2/шт; используем если совпадает ед. изм., иначе пропустим
                if si.product_uom_id == po_line.product_uom_id:
                    self.env["pmk.po.quote.line"].create({
                        "quote_id": quote.id,
                        "po_line_id": po_line.id,
                        "price_unit": round(si.price, 2),
                        "price_total": round(si.price * qty, 2),
                        "note": "из прайса",
                    })
                    quote.state = "received"
        return self.pmk_compare_get_data()

    def pmk_compare_upload_invoice(self, partner_id, file_b64, file_name, channel="mail"):
        """Загружает PDF/Excel/фото счёта, отправляет в фон на AI-распознавание (pmk.supplier.invoice).
        Поставщика выбирать заранее не обязательно — AI сам определит его по ИНН из счёта."""
        self.ensure_one()
        if not file_b64:
            raise UserError("Файл счёта пустой.")
        partner = self.env["res.partner"].browse(int(partner_id)).exists() if partner_id else self.env["res.partner"]
        if not partner:
            partner = self.partner_id

        quote = self.pmk_quote_ids.filtered(lambda q: q.partner_id == partner and partner != self.partner_id)[:1]
        if not quote:
            quote = self.env["pmk.po.quote"].create({
                "order_id": self.id,
                "partner_id": partner.id,
                "channel": channel or "mail",
                "state": "parsing",
                "file": file_b64,
                "file_name": file_name or "Счёт",
            })
        else:
            quote.write({
                "channel": channel or quote.channel,
                "state": "parsing",
                "file": file_b64,
                "file_name": file_name or "Счёт",
                "error_text": False,
            })

        if "pmk.supplier.invoice" in self.env:
            inv_vals = {
                "file": file_b64,
                "file_name": file_name or "Счёт",
            }
            # Не навязываем поставщика, если он был «Поставщик не выбран», пусть AI сам найдёт по ИНН
            if partner and partner != self.partner_id:
                inv_vals["partner_id"] = partner.id
            inv = self.env["pmk.supplier.invoice"].create(inv_vals)
            inv.action_recognize()
            quote.supplier_invoice_id = inv.id
        else:
            quote.state = "received"

        return self.pmk_compare_get_data()

    def pmk_compare_attach_invoice(self, supplier_invoice_id):
        """Привязывает уже распознанный pmk.supplier.invoice в сравнительную таблицу."""
        self.ensure_one()
        inv = self.env["pmk.supplier.invoice"].browse(int(supplier_invoice_id)).exists()
        if not inv:
            raise UserError("Счёт поставщика не найден.")
        partner = inv.partner_id or self.partner_id
        quote = self.pmk_quote_ids.filtered(lambda q: q.partner_id == partner)[:1]
        if not quote:
            quote = self.env["pmk.po.quote"].create({
                "order_id": self.id,
                "partner_id": partner.id,
                "channel": "mail",
                "state": "parsing",
                "supplier_invoice_id": inv.id,
                "file_name": inv.file_name or inv.display_name,
            })
        else:
            quote.write({
                "supplier_invoice_id": inv.id,
                "file_name": inv.file_name or inv.display_name,
                "state": "parsing",
            })
        quote._sync_from_supplier_invoice()
        return self.pmk_compare_get_data()

    def pmk_compare_set_cell(
        self, quote_id, po_line_id, price_total, note="", offered_format="", offered_qty=0.0, save_to_base=True
    ):
        self.ensure_one()
        quote = self.env["pmk.po.quote"].browse(int(quote_id)).exists()
        po_line = self.env["purchase.order.line"].browse(int(po_line_id)).exists()
        if not quote or quote.order_id != self or not po_line:
            return self.pmk_compare_get_data()
        total = float(price_total or 0.0)
        off_qty = float(offered_qty or 0.0)
        eff_qty = off_qty if off_qty > 0 else (po_line.product_qty or 1.0)
        off_fmt = (offered_format or "").strip()[:120]
        ql = quote.line_ids.filtered(lambda x: x.po_line_id == po_line)[:1]
        if total <= 0:
            if ql:
                ql.unlink()
        else:
            unit_price = round(total / eff_qty, 2) if eff_qty else 0.0
            vals = {
                "price_total": round(total, 2),
                "price_unit": unit_price,
                "offered_format": off_fmt,
                "offered_qty": off_qty,
                "note": (note or "в наличии")[:80],
            }
            if ql:
                if not ql.initial_price_total and ql.price_total > 0:
                    vals["initial_price_total"] = ql.price_total
                ql.write(vals)
            else:
                self.env["pmk.po.quote.line"].create({
                    "quote_id": quote.id,
                    "po_line_id": po_line.id,
                    "initial_price_total": round(total, 2),
                    **vals,
                })
            if quote.state == "waiting":
                quote.state = "received"

            # Сохраняем введённую вручную цену в базу «Цены поставщиков» (product.supplierinfo)
            if save_to_base and unit_price > 0 and po_line.product_id and quote.partner_id:
                tmpl = po_line.product_id.product_tmpl_id
                target_uom = po_line.product_uom_id
                if off_fmt:
                    fmt_uom = self.env["uom.uom"].sudo().search(
                        [("name", "=", f"Лист {off_fmt}")], limit=1
                    )
                    if fmt_uom:
                        target_uom = fmt_uom
                SI = self.env["product.supplierinfo"].sudo()
                si = SI.search([
                    ("partner_id", "=", quote.partner_id.id),
                    ("product_tmpl_id", "=", tmpl.id),
                    ("product_uom_id", "=", target_uom.id),
                ], order="id desc", limit=1)
                si_vals = {
                    "price": unit_price,
                    "date_start": fields.Date.today(),
                }
                if si:
                    si.write(si_vals)
                else:
                    SI.create({
                        "partner_id": quote.partner_id.id,
                        "product_tmpl_id": tmpl.id,
                        "product_uom_id": target_uom.id,
                        "min_qty": 1.0,
                        **si_vals,
                    })
        return self.pmk_compare_get_data()

    def pmk_compare_set_extra_services(self, quote_id, amount, note=""):
        """Задаёт сумму и состав доп. услуг (доставка, резка, упаковка) по поставщику."""
        self.ensure_one()
        q = self.env["pmk.po.quote"].browse(int(quote_id)).exists()
        if q and q.order_id == self:
            q.write({
                "extra_services_total": round(max(0.0, float(amount or 0.0)), 2),
                "extra_services_note": (note or "").strip()[:160],
            })
        return self.pmk_compare_get_data()

    def pmk_compare_select_cell(self, quote_id, po_line_id):
        self.ensure_one()
        po_line_id = int(po_line_id)
        quote_id = int(quote_id)
        all_qls = self.pmk_quote_ids.mapped("line_ids").filtered(lambda x: x.po_line_id.id == po_line_id)
        for ql in all_qls:
            ql.is_selected = (ql.quote_id.id == quote_id)
        return self.pmk_compare_get_data()

    def pmk_send_rfq_request(
        self, partner_id, channel="mail", line_ids=None, subject="", body_text="", attach_quote_id=False
    ):
        """Отправляет запрос счёта или сообщение об отторговке поставщику ВНУТРИ Odoo:
        - channel == 'mail': через встроенный почтовый сервер Odoo (mail.mail) + запись в ленту заявки.
        - channel in ('whatsapp', 'telegram', 'max'): через встроенный чат pmk.chat.thread (если подключён),
          иначе возвращает fallback_copy=True чтобы UI скопировал текст в буфер.
        Если передан attach_quote_id — прикрепляет PDF конкурентного счёта к письму / сообщению в чате.
        """
        self.ensure_one()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not partner:
            return {"ok": False, "message": "Поставщик не найден"}

        channel = (channel or "mail").strip().lower()
        self.pmk_compare_add_supplier(partner.id, channel)

        text = (body_text or "").strip()
        if not text:
            return {"ok": False, "message": "Пустой текст запроса"}

        att_datas, att_fname = (False, "")
        if attach_quote_id:
            att_q = self.env["pmk.po.quote"].browse(int(attach_quote_id)).exists()
            if att_q and att_q.order_id == self:
                att_datas, att_fname = self._pmk_get_quote_attachment(att_q)

        if channel == "mail":
            email_to = (getattr(partner, "pmk_price_email", False) or partner.email or "").strip()
            if not email_to:
                return {
                    "ok": False,
                    "fallback_copy": True,
                    "message": f"У «{partner.display_name}» не указан email — текст скопирован в буфер",
                }
            subj = (subject or f"Запрос счёта {self.name} — {self.company_id.name or 'ПМК Парк'}").strip()
            from markupsafe import escape as html_escape
            html_body = (
                "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
                "font-size:14px;line-height:1.5;color:#111827;'>"
                + "<br/>".join(str(html_escape(line)) for line in text.splitlines())
                + "</div>"
            )
            email_from = (
                self.env.user.email_formatted
                or self.company_id.email_formatted
                or "pmkpark@mail.ru"
            )
            mail_vals = {
                "subject": subj,
                "email_to": email_to,
                "email_from": email_from,
                "body_html": html_body,
                "model": "purchase.order",
                "res_id": self.id,
                "auto_delete": False,
            }
            mail_att_ids = []
            if att_datas:
                att = self.env["ir.attachment"].sudo().create({
                    "name": att_fname or "Счёт_конкурента.pdf",
                    "type": "binary",
                    "datas": att_datas,
                    "res_model": "purchase.order",
                    "res_id": self.id,
                })
                mail_vals["attachment_ids"] = [(6, 0, [att.id])]
                mail_att_ids = [att.id]
            mail = self.env["mail.mail"].sudo().create(mail_vals)
            try:
                mail.send(raise_exception=False)
            except Exception as exc:
                _logger.warning("pmk_send_rfq_request mail send warning for PO %s: %s", self.name, exc)
            att_note = f" (прикреплён файл: {html_escape(att_fname)})" if att_fname else ""
            self.message_post(
                body=f"✉ Запрос отправлен на <b>{html_escape(email_to)}</b> ({html_escape(partner.display_name)}){att_note}:<br/><pre style='white-space:pre-wrap;font-family:inherit;margin:6px 0 0;'>{html_escape(text)}</pre>",
                attachment_ids=mail_att_ids,
                subtype_xmlid="mail.mt_note",
            )
            return {
                "ok": True,
                "sent_via": "mail",
                "message": f"Письмо отправлено из Odoo на {email_to}" + (f" (+ {att_fname})" if att_fname else ""),
            }

        # Мессенджеры (WhatsApp / Telegram / Max) через встроенный чат pmk.chat.thread
        if "pmk.chat.thread" in self.env:
            Thread = self.env["pmk.chat.thread"].sudo()
            cand = Thread.search([
                ("partner_id", "=", partner.id),
                ("channel_id.state", "=", "connected"),
            ], order="last_message_at desc, id desc", limit=10)
            if not cand and partner.phone:
                digits = "".join(ch for ch in partner.phone if ch.isdigit())[-10:]
                if len(digits) >= 7:
                    cand = Thread.search([
                        ("external_peer_id", "ilike", digits),
                        ("channel_id.state", "=", "connected"),
                    ], order="last_message_at desc, id desc", limit=10)
            thread = cand.filtered(lambda t: (t.channel_id.channel_type or "").lower() == channel)[:1]
            if not thread:
                thread = cand[:1]
            if thread:
                try:
                    file_b64 = att_datas.decode("ascii") if isinstance(att_datas, bytes) else (att_datas or None)
                    self.env["pmk.chat.thread"].send_message(
                        thread.id, body=text, file_b64=file_b64, filename=att_fname or None
                    )
                    from markupsafe import escape as html_escape
                    self.message_post(
                        body=f"💬 Запрос отправлен в чат <b>{html_escape(thread.channel_id.name)}</b> ({html_escape(partner.display_name)}):<br/><pre style='white-space:pre-wrap;font-family:inherit;margin:6px 0 0;'>{html_escape(text)}</pre>",
                        subtype_xmlid="mail.mt_note",
                    )
                    return {
                        "ok": True,
                        "sent_via": channel,
                        "message": f"Отправлено в чат {thread.channel_id.name} ({partner.display_name})",
                    }
                except Exception as exc:
                    _logger.warning("pmk_send_rfq_request chat error for PO %s: %s", self.name, exc)
                    return {
                        "ok": False,
                        "fallback_copy": True,
                        "message": f"Не удалось отправить в чат ({exc}) — текст скопирован в буфер",
                    }

        return {
            "ok": False,
            "fallback_copy": True,
            "message": f"Чат ({channel.upper()}) с «{partner.display_name}» пока не подключён — текст скопирован в буфер",
        }

    def pmk_compare_auto_best(self):
        self.ensure_one()
        po_lines = self.order_line.filtered(lambda l: not l.display_type)
        # Для заявок на снабжение: определяем группу и поставщика по разделам (line_section) или прайсу товара
        supply_cat_by_line = {}
        supply_partner_by_cat = {}
        supply_partners = self.env["res.partner"].sudo()
        if self.pmk_is_supply:
            Partner = self.env["res.partner"].sudo()
            cur_sec = ""
            cur_partner = Partner
            for ol in self.order_line.sorted("sequence"):
                if ol.display_type == "line_section":
                    cur_sec = (ol.name or "").strip()
                    cur_partner = Partner.search([("name", "=", cur_sec)], limit=1) if cur_sec else Partner
                    if not cur_partner and cur_sec:
                        cur_partner = Partner.search([("name", "ilike", cur_sec)], limit=1)
                    continue
                if ol.display_type:
                    continue
                p = cur_partner
                if not p and ol.product_id and ol.product_id.seller_ids:
                    p = ol.product_id.seller_ids[:1].partner_id
                if not p and self.partner_id and not self.pmk_no_supplier:
                    p = self.partner_id
                cat_lbl = (p.name if p else cur_sec) or "Снабжение"
                supply_cat_by_line[ol.id] = cat_lbl
                if p:
                    supply_partner_by_cat.setdefault(cat_lbl, p)
                    supply_partners |= p
        all_qls = self.pmk_quote_ids.mapped("line_ids")
        for po_line in po_lines:
            cands = all_qls.filtered(lambda x: x.po_line_id == po_line and (x.price_total or 0) > 0)
            if not cands:
                continue
            best = min(cands, key=lambda x: x.price_total)
            for c in cands:
                c.is_selected = (c.id == best.id)
        return self.pmk_compare_get_data()

    def pmk_compare_remove_quote(self, quote_id):
        self.ensure_one()
        q = self.env["pmk.po.quote"].browse(int(quote_id)).exists()
        if q and q.order_id == self:
            q.unlink()
        return self.pmk_compare_get_data()

    def pmk_compare_toggle_stock(self, stock_id, po_line_id):
        """Резервирует или освобождает свой остаток / обрезок под строку заявки."""
        self.ensure_one()
        st = self.env["pmk.metal.stock"].browse(int(stock_id)).exists()
        po_line = self.env["purchase.order.line"].browse(int(po_line_id)).exists()
        if not st or not po_line or po_line.order_id != self:
            return self.pmk_compare_get_data()
        if st.state == "reserved" and st.reserved_po_line_id == po_line:
            st.write({"state": "available", "reserved_po_id": False, "reserved_po_line_id": False})
        elif st.state == "available":
            st.write({"state": "reserved", "reserved_po_id": self.id, "reserved_po_line_id": po_line.id})
        return self.pmk_compare_get_data()

    def pmk_compare_update_rating(self, partner_id, vals):
        """Позволяет редактировать 5 критериев рейтинга поставщика прямо из шапки матрицы."""
        self.ensure_one()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not partner:
            return self.pmk_compare_get_data()
        allowed = {}
        if "warehouse" in vals:
            allowed["pmk_warehouse_type"] = vals["warehouse"] or False
        if "distance" in vals:
            allowed["pmk_distance_score"] = str(vals["distance"]) if vals["distance"] else False
        if "loading" in vals:
            allowed["pmk_loading_score"] = str(vals["loading"]) if vals["loading"] else False
        if "deferral_days" in vals:
            allowed["pmk_deferral_days"] = int(vals["deferral_days"] or 0)
        if "loyalty" in vals:
            allowed["pmk_loyalty_score"] = str(vals["loyalty"]) if vals["loyalty"] else False
        if allowed:
            partner.write(allowed)
        return self.pmk_compare_get_data()

    def pmk_compare_create_pos(self):
        """Создаёт финальные заказы поставщикам (по одному на каждого выбранного поставщика)."""
        self.ensure_one()
        selected_qls = self.pmk_quote_ids.mapped("line_ids").filtered(lambda x: x.is_selected and x.price_total > 0)
        if not selected_qls:
            raise UserError("Выберите хотя бы одну ячейку с ценой поставщика в таблице сравнения.")

        by_quote = {}
        for ql in selected_qls:
            by_quote.setdefault(ql.quote_id, []).append(ql)

        created = []
        for quote, qls in by_quote.items():
            line_cmds = []
            for ql in qls:
                pl = ql.po_line_id
                final_qty = ql.offered_qty if (ql.offered_qty and ql.offered_qty > 0) else pl.product_qty
                final_fmt = ql.offered_format or pl.pmk_format or ""
                line_cmds.append((0, 0, {
                    "product_id": pl.product_id.id,
                    "name": pl.name or pl.product_id.display_name,
                    "product_qty": final_qty,
                    "product_uom_id": pl.product_uom_id.id,
                    "price_unit": ql.price_unit,
                    "pmk_format": final_fmt,
                    "pmk_weight_kg": pl.pmk_weight_kg or 0.0,
                    "date_planned": pl.date_planned or fields.Datetime.now(),
                }))
            if quote.extra_services_total and quote.extra_services_total > 0:
                svc_prod = self.env["product.product"].search(
                    [("type", "=", "service"), ("name", "ilike", "достав")], limit=1
                ) or self.env["product.product"].search([("type", "=", "service")], limit=1) or qls[0].po_line_id.product_id
                svc_desc = f"Доп. услуги ({quote.extra_services_note})" if quote.extra_services_note else "Доп. услуги (доставка / резка)"
                line_cmds.append((0, 0, {
                    "product_id": svc_prod.id,
                    "name": svc_desc,
                    "product_qty": 1.0,
                    "product_uom_id": svc_prod.uom_id.id,
                    "price_unit": quote.extra_services_total,
                    "pmk_format": "распределяется по себестоимости",
                    "pmk_weight_kg": 0.0,
                    "date_planned": fields.Datetime.now(),
                }))
            # Не копируем pmk_tech_spec_id — иначе дочерний заказ дублируется в «Заявках на металл»!
            # Связь с родительской заявкой хранится в pmk_parent_request_id и origin.
            inv_num = (quote.supplier_invoice_id.number or "").strip() if quote.supplier_invoice_id else ""
            new_po = self.env["purchase.order"].create({
                "partner_id": quote.partner_id.id,
                "partner_ref": inv_num or False,
                "origin": f"Заявка {self.name}",
                "pmk_parent_request_id": self.id,
                "pmk_sale_order_id": self.pmk_sale_order_id.id if self.pmk_sale_order_id else False,
                "pmk_deal_id": self.pmk_deal_id.id if self.pmk_deal_id else False,
                "pmk_task_id": self.pmk_task_id.id if self.pmk_task_id else False,
                "order_line": line_cmds,
            })
            # Обязательно прикрепляем оригинал счёта поставщика (из quote.file или pmk.supplier.invoice)
            att_datas, att_fname = self._pmk_get_quote_attachment(quote)
            if att_datas:
                att = self.env["ir.attachment"].create({
                    "name": att_fname or f"Счёт_{quote.partner_id.name}.pdf",
                    "type": "binary",
                    "datas": att_datas,
                    "res_model": "purchase.order",
                    "res_id": new_po.id,
                })
                new_po.message_post(
                    body=f"📄 Прикреплён оригинал счёта поставщика ({att.name}) из заявки {self.name}.",
                    attachment_ids=[att.id],
                    subtype_xmlid="mail.mt_note",
                )
            created.append({"id": new_po.id, "name": new_po.name, "partner": quote.partner_id.name, "total": round(new_po.amount_total, 2)})

        return {"created": created}

    def _pmk_group_supply_by_supplier(self):
        """Для заявок на снабжение (расходники) группирует позиции по поставщикам,
        а не по категориям металлопроката."""
        self.ensure_one()
        sections = self.order_line.filtered(lambda l: l.display_type == "line_section")
        if sections:
            sections.unlink()
        prod_lines = self.order_line.filtered(lambda l: not l.display_type)
        if not prod_lines:
            return True
        Seller = self.env["product.supplierinfo"].sudo()
        groups = {}
        for line in prod_lines:
            sup_name = ""
            if line.product_id:
                s = Seller.search(
                    [("product_tmpl_id", "=", line.product_id.product_tmpl_id.id)],
                    order="date_start desc, id desc",
                    limit=1,
                )
                if s and s.partner_id:
                    sup_name = s.partner_id.name
            if not sup_name and self.partner_id and not getattr(self, "pmk_no_supplier", False):
                sup_name = self.partner_id.name
            if not sup_name:
                sup_name = "Поставщик не указан"
            groups.setdefault(sup_name, []).append(line)

        seq = 10
        for sup_name in sorted(groups.keys(), key=lambda x: (x == "Поставщик не указан", x)):
            self.env["purchase.order.line"].create({
                "order_id": self.id,
                "display_type": "line_section",
                "name": sup_name,
                "sequence": seq,
                "product_qty": 0.0,
                "price_unit": 0.0,
            })
            seq += 10
            for l in groups[sup_name]:
                l.write({"sequence": seq})
                seq += 10
        return True

    def action_pmk_group_by_category(self):
        """Сортирует строки заявки по категориям поставки и вставляет строки-разделы
        (display_type='line_section') с указанием приоритетных поставщиков категории."""
        self.ensure_one()
        if getattr(self, "pmk_is_supply", False):
            return self._pmk_group_supply_by_supplier()
        CAT_ORDER = [
            "Лист",
            "Тонкий лист с покрытием",
            "Трубы",
            "Фасонный прокат",
            "Сортовой прокат",
            "Метизы",
        ]
        # Берём приоритетных поставщиков: включённых в рассылку или с оценкой ★
        Partner = self.env["res.partner"].sudo()
        priority_sups = Partner.search(
            [
                ("is_company", "=", True),
                ("pmk_supply_ids", "!=", False),
                "|",
                ("pmk_price_mailing", "=", True),
                ("pmk_supplier_rating", ">", 0),
            ],
            order="pmk_supplier_rating desc, supplier_rank desc, name asc",
            limit=80,
        )
        all_sups = Partner.search(
            [("is_company", "=", True), ("pmk_supply_ids", "!=", False)],
            order="pmk_price_mailing desc, pmk_supplier_rating desc, name asc",
            limit=120,
        )

        def _short_name(name):
            s = re.sub(r"^(?:ООО|АО|ПАО|ГК|ИП|ТД)\s+", "", name or "").strip()
            s = s.split(",")[0].split("(")[0].strip()
            return s.strip(" «»\"'")

        def _sups_for_cat(cat_name):
            picked = [_short_name(s.name) for s in priority_sups if cat_name in s.pmk_supply_ids.mapped("name")]
            if not picked:
                picked = [_short_name(s.name) for s in all_sups if cat_name in s.pmk_supply_ids.mapped("name")]
            # Дедупликация с сохранением порядка, максимум 5 приоритетных
            uniq = list(dict.fromkeys(x for x in picked if x))
            if not uniq:
                return ""
            if len(uniq) <= 5:
                return ", ".join(uniq)
            return ", ".join(uniq[:5]) + f" +{len(uniq) - 5}"

        # Удаляем старые авто-разделы (пустые line_section) и группируем реальные товарные строки
        old_sections = self.order_line.filtered(lambda l: l.display_type == "line_section")
        if old_sections:
            old_sections.unlink()

        prod_lines = self.order_line.filtered(lambda l: not l.display_type)
        grouped = {}
        for line in prod_lines:
            grp = _guess_supply_category(
                line.product_id.name if line.product_id else (line.name or ""),
                line.pmk_format or "",
            )
            grouped.setdefault(grp, []).append(line)

        ordered_cats = [g for g in PROCUREMENT_GROUP_ORDER if g in grouped] + [
            g for g in grouped if g not in PROCUREMENT_GROUP_ORDER
        ]
        seq = 10
        Line = self.env["purchase.order.line"]
        for cat in ordered_cats:
            Line.create({
                "order_id": self.id,
                "display_type": "line_section",
                "name": cat,
                "sequence": seq,
                "product_qty": 0.0,
                "price_unit": 0.0,
            })
            seq += 10
            for line in grouped[cat]:
                line.sequence = seq
                seq += 10
        return True


class PurchaseOrderLineSuggestedSuppliers(models.Model):
    _inherit = "purchase.order.line"

    pmk_suggested_suppliers = fields.Char(
        string="Поставщики",
        compute="_compute_pmk_suggested_suppliers",
        help="Подходящие поставщики из «Реестра поставщиков» по категории этого материала.",
    )

    @api.depends("product_id", "name", "pmk_format")
    def _compute_pmk_suggested_suppliers(self):
        # Один общий запрос на весь рекордсет — быстро и без N+1
        Partner = self.env["res.partner"].sudo()
        suppliers = Partner.search(
            [("is_company", "=", True), ("pmk_supply_ids", "!=", False)],
            order="pmk_price_mailing desc, pmk_supplier_rating desc, supplier_rank desc, name asc",
            limit=120,
        )
        by_cat = {}
        for s in suppliers:
            short = re.sub(r"^(?:ООО|АО|ПАО|ГК|ИП|ТД)\s+", "", s.name or "").strip(" «»\"'")
            short = short.split(",")[0].split("(")[0].strip()
            for cat in s.pmk_supply_ids:
                by_cat.setdefault(cat.name, []).append(short)

        for line in self:
            if line.display_type or (not line.product_id and not line.name):
                line.pmk_suggested_suppliers = ""
                continue
            cat_name = _guess_supply_category(
                line.product_id.name if line.product_id else line.name,
                line.pmk_format or "",
            )
            names = by_cat.get(cat_name, [])
            if not names:
                line.pmk_suggested_suppliers = ""
            elif len(names) <= 2:
                line.pmk_suggested_suppliers = ", ".join(names)
            else:
                line.pmk_suggested_suppliers = f"{names[0]}, {names[1]} +{len(names) - 2}"


class PmkMetalGradeSmartDropdown(models.Model):
    _inherit = "pmk.metal.grade"

    @api.model
    def name_search(self, name="", domain=None, operator="ilike", limit=100):
        """В пустой выпадашке (без ввода текста) показываем только марки стали,
        на которые реально есть цены в «Ценах поставщиков» — без редкого шума вроде 15ХСНД.
        Как только пользователь начинает печатать — ищем по всем маркам."""
        if (name or "").strip():
            return super().name_search(name=name, domain=domain, operator=operator, limit=limit)
        # Находим названия марок, у которых есть активные цены в product.supplierinfo
        self.env.cr.execute("""
            SELECT DISTINCT pav.name->>'en_US'
              FROM product_supplierinfo si
              JOIN product_product pp ON pp.id = si.product_id
              JOIN product_variant_combination pvc ON pvc.product_product_id = pp.id
              JOIN product_template_attribute_value ptav ON ptav.id = pvc.product_template_attribute_value_id
              JOIN product_attribute_value pav ON pav.id = ptav.product_attribute_value_id
              JOIN product_attribute pa ON pa.id = pav.attribute_id
             WHERE si.price > 0
               AND (pa.name->>'en_US' = 'Марка стали' OR pa.name->>'ru_RU' = 'Марка стали')
        """)
        priced_names = {r[0] for r in self.env.cr.fetchall() if r[0]}
        priced_names.add("Ст3сп")
        dom = list(domain or []) + [("name", "in", list(priced_names))]
        res = super().name_search(name="", domain=dom, operator=operator, limit=limit)
        if res:
            return res
        return super().name_search(name="", domain=domain, operator=operator, limit=limit)
