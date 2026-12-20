# -*- coding: utf-8 -*-
"""Расчёт → черновик счёта покупателю (разбор UX, шаг З-9, 09.10.2026).

Решение Антона 09.10.2026: «Счёт как таковой создаётся на этапе расчёта,
возможно меняется или дополняется», а отправляется, когда сформировали,
прописали условия и согласовали. Выбор Антона — черновик КНОПКОЙ «Счёт» в
расчёте (не сам и не стадией сделки).

КНОПКА «СЧЁТ» (action_pmk_invoice). Счёт — один на сделку:
  • счёта нет — черновик из этого расчёта (клиент, организация, сделка,
    изделия с ценой строками) — и открыть;
  • черновик этого расчёта — обновить из расчёта и открыть;
  • черновик другого расчёта той же сделки — переключить на этот (с
    заметкой), новый счёт не заводим;
  • отправлен или в работе — открыть его с подсказкой: изменения расчёта
    войдут как «ред. N» при «Отправить КП» (в работе — не войдут);
  • отменён у сделки в работе (восстановили после «Проиграно», отменили
    руками) — снова черновик; если отменённый уже уходил клиенту и расчёт с
    тех пор изменился — прежнее содержание сохраняется редакцией;
  • отменён у проигранной сделки — открыть с подсказкой.
Нет сделки или клиента — ошибка словами: документ без них не собрать.

ЧЕРНОВИК ИДЁТ ЗА РАСЧЁТОМ. Сохранили расчёт (состав, количество, цена,
клиент, организация) — строки-изделия черновиков с этим расчётом
пересобираются сами (_pmk_sync_draft_invoices): без редакций, услуги не
трогаются. Отправленный счёт не меняется — на нём плашка «расчёт изменился
после отправки», новая редакция — при «Отправить КП». Пересборка идёт через
sudo: расчёт правит и технолог без прав на счета. Сбой пересборки не роняет
сохранение расчёта: откат до точки сохранения и заметка в ленте счёта.
"""
import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .sale_order import SKIP, money_text

_logger = logging.getLogger(__name__)

# Контекст: изделия пишутся внутри записи расчёта — пересборка один раз, после.
SPEC_WRITING = "pmk_orders_spec_writing"
SPEC_FIELDS = frozenset({"product_ids", "partner_id", "pmk_org_id",
                         "cat_metal", "cat_dobor", "cat_vent"})  # категории — 12.10.2026
PRODUCT_FIELDS = frozenset({"name", "qty", "price_customer_unit", "sequence", "spec_id"})


class MetalSpecInvoice(models.Model):
    _inherit = "pmk.metal.spec"

    pmk_buy_choices_json = fields.Text(
        "Выбранные форматы закупки",
        default="{}",
        help="JSON-словарь {ключ_материала: код_формата} с выбором менеджера на вкладке «Металл».",
    )

    pmk_hdr_weight_text = fields.Char("Вес продукции", compute="_compute_pmk_hdr_kpis")
    pmk_hdr_metal_cost_text = fields.Char("Металл к закупке", compute="_compute_pmk_hdr_kpis")
    pmk_hdr_margin_text = fields.Char("Маржа над металлом", compute="_compute_pmk_hdr_kpis")
    pmk_hdr_client_price_text = fields.Char("Цена клиенту", compute="_compute_pmk_hdr_kpis")
    pmk_hdr_unpriced_text = fields.Char("Без цены клиенту", compute="_compute_pmk_hdr_kpis")
    pmk_hdr_no_metal_price_text = fields.Char("Нет цены на металл", compute="_compute_pmk_hdr_kpis")

    dobor_primary_id = fields.Many2one(
        "pmk.dobor.order", compute="_compute_primary_child_orders", string="Основная доборка",
    )
    vent_primary_id = fields.Many2one(
        "pmk.vent.hood.order", compute="_compute_primary_child_orders", string="Основной заказ вентзонтов",
    )
    dobor_line_ids = fields.Many2many(inverse="_inverse_dobor_line_ids")
    vent_line_ids = fields.Many2many(inverse="_inverse_vent_line_ids")

    @api.depends("dobor_order_ids", "vent_order_ids")
    def _compute_primary_child_orders(self):
        for spec in self:
            spec.dobor_primary_id = spec.dobor_order_ids[:1]
            spec.vent_primary_id = spec.vent_order_ids[:1]

    def _inverse_dobor_line_ids(self):
        # Строки правятся/создаются напрямую в pmk.dobor.order.line (order_id задаётся через context/create).
        pass

    def _inverse_vent_line_ids(self):
        # Строки правятся/создаются напрямую в pmk.vent.hood (order_id задаётся через context/create).
        pass

    def _compute_pmk_hdr_kpis(self):
        def _fmt_rub(val):
            return "%s ₽" % ("{:,.0f}".format(round(val)).replace(",", " "))

        for spec in self:
            kg = float(spec.total_weight or 0.0)
            if not kg:
                spec.pmk_hdr_weight_text = False
            elif kg >= 1000:
                spec.pmk_hdr_weight_text = ("%.3f т" % (kg / 1000.0)).replace(".", ",")
            else:
                spec.pmk_hdr_weight_text = ("%.1f кг" % kg).replace(".", ",")

            cost = float((spec["total_cost_fact"] if "total_cost_fact" in spec._fields else 0.0) or 0.0)
            price = float((spec["price_customer_total"] if "price_customer_total" in spec._fields else 0.0) or 0.0)
            margin_amt = float((spec["margin_amount"] if "margin_amount" in spec._fields else 0.0) or 0.0)
            margin_pct = float((spec["margin_pct"] if "margin_pct" in spec._fields else 0.0) or 0.0)

            spec.pmk_hdr_metal_cost_text = _fmt_rub(cost) if cost else "—"
            spec.pmk_hdr_client_price_text = _fmt_rub(price) if price else "—"
            if margin_amt or margin_pct:
                spec.pmk_hdr_margin_text = "%s (%s%%)" % (_fmt_rub(margin_amt), ("%.1f" % margin_pct).replace(".", ","))
            else:
                spec.pmk_hdr_margin_text = "—"

            # Без цены клиенту (изделия) и нет цены на металл (строки металлопроката)
            raw_sum = {}
            if "pmk_summary" in spec._fields and spec.pmk_summary:
                raw_sum = spec.pmk_summary if isinstance(spec.pmk_summary, dict) else {}
            unpriced = int(raw_sum.get("unpriced") or 0)
            no_metal_price = int((spec["no_price_count"] if "no_price_count" in spec._fields else 0) or 0)
            spec.pmk_hdr_unpriced_text = ("Без цены клиенту: %d изд." % unpriced) if unpriced else False
            spec.pmk_hdr_no_metal_price_text = ("Нет цены на металл: %d поз." % no_metal_price) if no_metal_price else False

    def action_pmk_spec_purchase_request(self):
        """Кнопка «Заявка на закупку» на вкладке «Металл» внутри документа Расчёт (pmk.metal.spec)."""
        self.ensure_one()
        order = self.env["sale.order"].search([
            ("pmk_spec_id", "=", self.id),
            ("pmk_is_revision", "=", False),
        ], limit=1)
        return self.pmk_create_purchase_from_metal_tab(order=order)

    def pmk_create_purchase_from_metal_tab(self, order=None):
        """Создаёт/обновляет ОДНУ единую заявку на металл (purchase.order)
        строго 1-в-1 по позициям вкладки «Металл» (без разбивки по поставщикам,
        чтобы снабженец мог делать сравнительные таблицы)."""
        from odoo import Command
        self.ensure_one()
        tab = self.pmk_metal_purchase_tab()
        items = tab.get("items") or []
        if not items:
            raise UserError(_("Во вкладке «Металл» нет позиций для формирования заявки."))

        PO = self.env["purchase.order"]
        Product = self.env["product.product"]
        uom_unit = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        uom_m = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)

        if hasattr(PO, "_pmk_no_supplier_partner"):
            partner = PO._pmk_no_supplier_partner()
        else:
            partner = self.env["res.partner"].search([("name", "=", "Поставщик не выбран")], limit=1)
            if not partner:
                partner = self.env["res.partner"].sudo().create({"name": "Поставщик не выбран"})

        # Привязываем к техрасчёту (если есть), чтобы заявка была видна в «Заявках на металл»
        tech = self if getattr(self, "pmk_kind", None) == "tech" else self.env["pmk.metal.spec"]
        if not tech and order:
            if "pmk_tech_spec_id" in order._fields and order.pmk_tech_spec_id:
                tech = order.pmk_tech_spec_id
            elif "pmk_source_spec_id" in self._fields:
                tech = self.env["pmk.metal.spec"].search([
                    ("pmk_source_spec_id", "=", self.id),
                    ("pmk_kind", "=", "tech"),
                ], limit=1)

        def _get_or_create_product(name, grp):
            pname = (name or "").strip() or ("Метизы и комплектующие" if grp == "fastener" else "Металлопрокат (прочее)")
            rec = Product.search([("name", "=", pname)], limit=1)
            if not rec:
                rec = Product.sudo().create({
                    "name": pname,
                    "type": "consu",
                    "purchase_ok": True,
                    "sale_ok": False,
                    "uom_id": (uom_unit.id if (grp == "fastener" and uom_unit) else False) or self.env.ref("uom.product_uom_unit").id,
                })
            return rec

        line_cmds = []
        for idx, it in enumerate(items, 1):
            prod = Product.browse(int(it["product_id"])).exists() if it.get("product_id") else Product.browse()
            if not prod and it.get("name"):
                prod = (
                    Product.search([("name", "=", it["name"])], limit=1)
                    or Product.search([("name", "ilike", it["name"])], limit=1)
                )
            if not prod:
                prod = _get_or_create_product(it.get("name"), it.get("group") or "")

            opts = it.get("options") or []
            sel_code = it.get("selected_code") or ""
            opt = next((o for o in opts if o.get("code") == sel_code), None) or (opts[0] if opts else {})

            grp = it.get("group") or ""
            wanted_uom = prod.uom_id
            if opt and float(opt.get("buy_qty") or 0) > 0:
                qty = round(float(opt["buy_qty"]), 2)
                ukind = opt.get("buy_uom_kind") or ""
                if ukind == "sheet" and uom_unit:
                    wanted_uom = uom_unit
                elif ukind == "m" and uom_m:
                    wanted_uom = uom_m
            elif grp == "fastener":
                qty = float(it.get("qty_pcs") or 1.0)
                if uom_unit:
                    wanted_uom = uom_unit
            elif grp == "linear":
                qty = round(float(it.get("length_m") or 1.0), 2)
                if uom_m:
                    wanted_uom = uom_m
            else:
                qty = round(float(it.get("buy_weight_kg") or it.get("weight_kg") or 1.0), 2)

            qty = max(qty, 0.01)
            # Проверяем совместимость категории единицы измерения с карточкой товара
            prod_uom = prod.uom_id
            if wanted_uom and prod_uom and getattr(wanted_uom, "category_id", None) != getattr(prod_uom, "category_id", None):
                final_uom = prod_uom
            else:
                final_uom = wanted_uom or prod_uom

            cost = float(it.get("cost") or 0.0)
            price_unit = round(cost / qty, 2) if cost > 0 else 0.0

            grade_part = (" · " + it["grade"]) if it.get("grade") else ""
            sub_part = (" (%s)" % it["buy_sub"]) if it.get("buy_sub") else ""
            w_kg = float(it.get("buy_weight_kg") or it.get("weight_kg") or 0.0)
            w_part = (", %.1f кг" % w_kg) if w_kg > 0 else ""
            fmt_text = "%s%s" % (it.get("buy_main") or "", grade_part)
            desc = "%s%s — %s%s%s" % (
                it.get("name") or prod.display_name,
                grade_part,
                it.get("buy_main") or "",
                sub_part,
                w_part,
            )

            lvals = {
                "sequence": idx * 10,
                "product_id": prod.id,
                "name": desc,
                "product_qty": qty,
                "price_unit": price_unit,
            }
            pol_fields = self.env["purchase.order.line"]._fields
            if "pmk_format" in pol_fields:
                lvals["pmk_format"] = fmt_text.strip()
            if "pmk_weight_kg" in pol_fields:
                lvals["pmk_weight_kg"] = round(w_kg, 1) if w_kg > 0 else 0.0
            if final_uom:
                uom_field = "product_uom_id" if "product_uom_id" in pol_fields else "product_uom"
                lvals[uom_field] = final_uom.id
            line_cmds.append(Command.create(lvals))

        # Ищем существующую черновую заявку для этого счёта/расчёта без поставщика
        origin_ref = (order.name if order else self.name) or ""
        dom = [("state", "=", "draft"), ("partner_id", "=", partner.id)]
        if tech and "pmk_tech_spec_id" in PO._fields:
            dom.append(("pmk_tech_spec_id", "=", tech.id))
        else:
            dom.append(("origin", "=", origin_ref))
        po = PO.search(dom, order="id desc", limit=1)

        if po:
            po.write({"order_line": [Command.clear()] + line_cmds})
        else:
            po_vals = {
                "partner_id": partner.id,
                "origin": origin_ref,
                "order_line": line_cmds,
            }
            if tech and "pmk_tech_spec_id" in PO._fields:
                po_vals["pmk_tech_spec_id"] = tech.id
            if order and "pmk_sale_order_id" in PO._fields:
                po_vals["pmk_sale_order_id"] = order.id
            if self.opportunity_id and "pmk_deal_id" in PO._fields:
                po_vals["pmk_deal_id"] = self.opportunity_id.id
            po = PO.create(po_vals)

        return {
            "type": "ir.actions.act_window",
            "name": _("Заявка на металл"),
            "res_model": "purchase.order",
            "res_id": po.id,
            "views": [(False, "form")],
            "target": "current",
        }

    def pmk_set_buy_choice(self, item_key, option_code):
        """Сохранить выбранный менеджером формат закупки (длина хлыста / размер листа / бухта)
        и вернуть обновлённую сводку вкладки «Металл»."""
        self.ensure_one()
        self.check_access("write")
        try:
            choices = json.loads(self.pmk_buy_choices_json or "{}")
            if not isinstance(choices, dict):
                choices = {}
        except (TypeError, ValueError):
            choices = {}
        if option_code:
            choices[str(item_key)] = str(option_code)
        else:
            choices.pop(str(item_key), None)
        self.with_context(**{SPEC_WRITING: True}).write({
            "pmk_buy_choices_json": json.dumps(choices, ensure_ascii=False),
        })
        return self.pmk_metal_purchase_tab()

    def pmk_doc_menu(self):
        """«Создать → Счёт» первым пунктом (pmk_deal — меню расчёта). Не у
        технического расчёта: счёт идёт из расчёта КП (pmk_tech). Несохранённый
        расчёт — пункт есть: меню сохранит, сервер проверит сделку."""
        menu = super().pmk_doc_menu()
        spec = self[:1]
        tech = "pmk_kind" in self._fields and spec.pmk_kind == "tech"
        if self.env.user.has_group("sales_team.group_sale_salesman") and not tech and (
                not spec or spec.opportunity_id):
            menu["create"].insert(0, {"key": "invoice", "label": _("Счёт"), "icon": "fa-file-text-o",
                                      "method": "action_pmk_invoice"})
        return menu

    def action_pmk_invoice(self):
        """Кнопка «Счёт» в расчёте — см. шапку файла."""
        self.ensure_one()
        spec = self
        deal = spec.opportunity_id
        if not deal:
            raise UserError(_(
                "Счёт покупателю — один на сделку: сначала укажите сделку в расчёте."))
        Order = self.env["sale.order"]
        if not Order.has_access("create"):
            raise UserError(_(
                "Заводить счета покупателям вам нельзя по правам — скажите руководителю."))
        partner = Order._pmk_invoice_partner(deal, spec)
        if not partner:
            raise UserError(_(
                "Укажите клиента в сделке или в расчёте — без него счёт не собрать."))
        org = spec.pmk_org_id or deal.pmk_org_id
        lead = deal.sudo().with_context(**{SKIP: True})
        invoice = lead._pmk_current_invoice()
        notify = None
        if not invoice:
            invoice = Order._pmk_create_from_spec(lead, spec, partner, org)
            text = _(
                "Черновик счёта покупателю %(invoice)s из расчёта %(spec)s: изделий %(count)s, "
                "сумма %(total)s. Отправленным он станет по «Отправить КП».",
                invoice=invoice.display_name, spec=spec.name,
                count=len(invoice.order_line.filtered("pmk_from_spec")),
                total=money_text(self.env, invoice.amount_total, invoice.currency_id))
            lead._pmk_orders_note(text)
            invoice._pmk_note(text)
            # 20.10.2026: стадия — за документом: счёт завели — «Счёт выставлен».
            # SKIP: черновик НЕ отмечается «Отправлен» (это делает отправка
            # клиенту или ручной перенос сделки).
            lead._pmk_doc_stage("pmk_deal.stage_invoiced")
        elif invoice.state == "draft":
            old = invoice.pmk_spec_id
            invoice._pmk_sync_from_spec(spec)
            if old != spec:
                text = _("Черновик счёта %(invoice)s переключён с расчёта %(old)s на %(spec)s.",
                         invoice=invoice.display_name, old=old.name or _("(нет)"),
                         spec=spec.name)
                lead._pmk_orders_note(text)
                invoice._pmk_note(text)
        elif invoice.state == "cancel" and deal.active and deal.won_status != "lost":
            invoice._pmk_reopen_draft(spec, partner, org)
            text = _("Счёт покупателю %(invoice)s снова «Черновик» — из расчёта %(spec)s.",
                     invoice=invoice.display_name, spec=spec.name)
            lead._pmk_orders_note(text)
            invoice._pmk_note(text)
        elif invoice.state == "cancel":
            notify = _("Сделка проиграна — счёт %s отменён. Чтобы вернуть его, восстановите "
                       "сделку.", invoice.display_name)
        elif invoice.state == "sale":
            notify = _("Счёт %s в работе (оплачен) — изменения расчёта в него не попадут.",
                       invoice.display_name)
        else:
            notify = _("Счёт %(invoice)s уже отправлен. Изменения расчёта войдут в него как "
                       "ред. %(next)s — по «Отправить КП».",
                       invoice=invoice.display_name, next=(invoice.pmk_revision or 1) + 1)
        return self._pmk_open_invoice(invoice, notify)

    def _pmk_open_invoice(self, invoice, notify=None):
        """Форма счёта; нет права читать (чужой счёт у продавца «только свои») —
        уведомление с номером."""
        mine = invoice.with_env(self.env)
        if not mine.has_access("read"):
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Счёт покупателю"),
                    "message": _("Счёт сделки — %s; открыть его вам нельзя по правам.",
                                 invoice.sudo().display_name),
                    "type": "warning",
                    "sticky": False,
                },
            }
        action = mine._pmk_form_action()
        if not notify:
            return action
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Счёт покупателю"),
                "message": notify,
                "type": "info",
                "sticky": False,
                "next": action,
            },
        }

    def pmk_invoice_calc_dashboard(self):
        """Данные для единого полотна вкладки «Расчёт» внутри счёта (без вложенных вкладок):
        KPI, все позиции расчёта (все категории в одном списке) и сводка металла к закупке."""
        self.ensure_one()
        self.check_access("read")

        # 1. Единый список позиций из pmk_summary (fields.Json — может быть dict или str)
        raw_summary = {}
        if "pmk_summary" in self._fields and self.pmk_summary:
            if isinstance(self.pmk_summary, dict):
                raw_summary = self.pmk_summary
            else:
                try:
                    raw_summary = json.loads(self.pmk_summary)
                except (TypeError, ValueError):
                    raw_summary = {}
        rows = [dict(r) for r in (raw_summary.get("rows") or [])]

        # Добавляем product_id и стоимость металла для строк конструкций/ручных
        prod_map = {p.id: p for p in self.product_ids}
        for row in rows:
            key = row.get("key") or ""
            if key.startswith("metal-"):
                try:
                    pid = int(key.split("-", 1)[1])
                except (ValueError, IndexError):
                    pid = False
                prod = prod_map.get(pid)
                if prod:
                    row["product_id"] = prod.id
                    row["cost_total"] = round(
                        (prod["cost_fact_total"] if "cost_fact_total" in prod._fields else 0.0) or 0.0, 2
                    )
                    row["no_price"] = int(
                        (prod["no_price_count"] if "no_price_count" in prod._fields else 0) or 0
                    )
                    row["has_details"] = bool(prod.line_ids)

        # 2. Агрегированная сводка «Металл к закупке» по всем деталям расчёта
        metal_buckets = {}
        for line in self.product_ids.mapped("line_ids"):
            item = (
                line.profile_id if line.calc_mode == "linear"
                else line.sheet_id if line.calc_mode == "sheet"
                else line.fastener_id if line.calc_mode == "fastener"
                else line.paint_id
            )
            name = (item.display_name if item else None) or getattr(line, "pmk_text", None) or line.detail_name or "—"
            grade = line.grade_id.display_name if line.grade_id else (getattr(line, "pmk_grade_text", None) or "")
            kind_label = {
                "linear": "Прокат",
                "sheet": "Лист",
                "fastener": "Метизы",
                "paint": "Покрытие",
            }.get(line.calc_mode, "")
            bkey = (line.calc_mode, name, grade)
            b = metal_buckets.get(bkey)
            if not b:
                b = {
                    "kind": kind_label,
                    "calc_mode": line.calc_mode,
                    "name": name,
                    "grade": grade,
                    "weight_kg": 0.0,
                    "cost": 0.0,
                    "price_ton": round((line["price_per_ton"] if "price_per_ton" in line._fields else 0.0) or 0.0, 2),
                    "no_price": False,
                }
                metal_buckets[bkey] = b
            b["weight_kg"] += (line.weight_total or 0.0)
            b["cost"] += (line["cost_fact_total"] if "cost_fact_total" in line._fields else 0.0) or 0.0
            if "price_state" in line._fields and line.price_state == "no_price":
                b["no_price"] = True
            elif not b["price_ton"] and "price_per_ton" in line._fields and line.price_per_ton:
                b["price_ton"] = round(line.price_per_ton, 2)

        # Добавляем лист от вентзонтов и доборных элементов в сводку «Металл к закупке»
        if "vent_order_ids" in self._fields:
            for hood in self.vent_order_ids.mapped("line_ids"):
                w_kg = (getattr(hood, "total_mass_net_kg", 0.0) or 0.0)
                if not w_kg:
                    continue
                sheet_name = hood.sheet_id.display_name if hood.sheet_id else "Лист (вентзонты)"
                coat_name = hood.coating_id.name if hood.coating_id else ""
                bkey = ("vent_sheet", sheet_name, coat_name)
                b = metal_buckets.get(bkey)
                if not b:
                    b = {
                        "kind": "Лист (зонты)",
                        "calc_mode": "sheet",
                        "name": sheet_name,
                        "grade": coat_name,
                        "weight_kg": 0.0,
                        "cost": 0.0,
                        "price_ton": 0.0,
                        "no_price": False,
                    }
                    metal_buckets[bkey] = b
                b["weight_kg"] += w_kg

        if "dobor_order_ids" in self._fields:
            from .dobor_invoice_wizard import _dobor_sheet_price_sqm
            _day = fields.Date.context_today(self)
            for dline in self.dobor_order_ids.mapped("line_ids"):
                w_kg = (getattr(dline, "weight_total", 0.0) or 0.0)
                if not w_kg:
                    continue
                sheet_name = dline.sheet_id.display_name if dline.sheet_id else "Лист (доборка)"
                coat_name = dline.coating_id.name if dline.coating_id else ""
                p_sqm, mps = _dobor_sheet_price_sqm(self.env, dline.sheet_id, dline.coating_id, _day)
                d_area = float(getattr(dline, "area_total", 0.0) or 0.0) or (
                    float(dline.developed_width or 0.0) * float(dline.plank_length or 0.0) * float(dline.qty or 1) / 1e6
                )
                d_cost = round(d_area * p_sqm, 2) if (p_sqm > 0 and d_area > 0) else 0.0
                d_ton = round(p_sqm / mps * 1000.0, 2) if (p_sqm > 0 and mps > 0) else 0.0
                bkey = ("dobor_sheet", sheet_name, coat_name)
                b = metal_buckets.get(bkey)
                if not b:
                    b = {
                        "kind": "Лист (доборка)",
                        "calc_mode": "sheet",
                        "name": sheet_name,
                        "grade": coat_name,
                        "weight_kg": 0.0,
                        "cost": 0.0,
                        "price_ton": d_ton,
                        "no_price": d_cost <= 0,
                    }
                    metal_buckets[bkey] = b
                b["weight_kg"] += w_kg
                b["cost"] += d_cost
                if d_ton and not b["price_ton"]:
                    b["price_ton"] = d_ton
                if d_cost > 0:
                    b["no_price"] = False

        metal_rows = []
        for b in metal_buckets.values():
            b["weight_kg"] = round(b["weight_kg"], 1)
            b["cost"] = round(b["cost"], 2)
            metal_rows.append(b)
        metal_rows.sort(key=lambda r: (r["no_price"] is False, -r["cost"], r["name"]))

        # 3. KPI
        price_total = round((self["price_customer_total"] if "price_customer_total" in self._fields else 0.0) or 0.0, 2)
        cost_fact = round((self["total_cost_fact"] if "total_cost_fact" in self._fields else 0.0) or 0.0, 2)
        margin_amt = round((self["margin_amount"] if "margin_amount" in self._fields else 0.0) or 0.0, 2)
        margin_pct = round((self["margin_pct"] if "margin_pct" in self._fields else 0.0) or 0.0, 1)
        no_price_cnt = int((self["no_price_count"] if "no_price_count" in self._fields else 0) or 0)
        unpriced_cnt = int(raw_summary.get("unpriced") or 0)

        return {
            "spec_id": self.id,
            "spec_name": self.name or "",
            "can_write": self.has_access("write"),
            "kpi": {
                "price_total": price_total,
                "cost_fact": cost_fact,
                "margin_amount": margin_amt,
                "margin_pct": margin_pct,
                "weight_t": round(self.total_weight_t or 0.0, 3),
                "weight_kg": round(self.total_weight or 0.0, 1),
                "total_products": len(rows),
                "total_details": int(self.total_details or 0),
                "no_price_count": no_price_cnt,
                "unpriced_count": unpriced_cnt,
            },
            "rows": rows,
            "metal_rows": metal_rows,
            "grid": self.pmk_calc_unified_rows(),
        }

    def _pmk_locked_product_sources(self):
        """Словарь {product_id: 'Название калькулятора'} для позиций pmk.metal.spec.product,
        которые пришли из типовых калькуляторов (закладные, болты, колодцы, пластины и т.д.)
        и не должны редактироваться вручную в общей таблице расчёта."""
        self.ensure_one()
        if not self.product_ids:
            return {}
        calc_labels = {
            "pmk_zakladnye.product_zk_typical": "Закладные (1.400)",
            "pmk_bolt.product_bolt_typical": "Болты (БФ)",
            "pmk_kolodec.product_kolodec_typical": "Колодцы (ТПР)",
            "pmk_orders.product_plate_typical": "Пластины (лазер)",
            "pmk_orders.product_fence_typical": "Заборы 3D",
            "pmk_orders.product_ebk_typical": "ЭБК",
            "pmk_orders.product_gutter_typical": "Водосточка",
        }
        tmpl_to_label = {}
        for xid, label in calc_labels.items():
            rec = self.env.ref(xid, raise_if_not_found=False)
            if rec:
                tmpl_to_label[rec.id] = label
        if not tmpl_to_label:
            return {}
        lines = self.env["sale.order.line"].sudo().search([
            ("pmk_spec_product_id", "in", self.product_ids.ids),
        ])
        locked = {}
        for l in lines:
            tmpl = l.product_template_id or l.product_id.product_tmpl_id
            if tmpl and tmpl.id in tmpl_to_label:
                locked[l.pmk_spec_product_id.id] = tmpl_to_label[tmpl.id]
        return locked

    def pmk_calc_unified_rows(self):
        """Единая Excel-таблица Бутика для вкладки «Расчёт» внутри счёта:
        конструкции (редактируемые) + позиции из калькуляторов (закладные, болты,
        колодцы, вентзонты, доборка — в том же формате, но только просмотр 🔒)."""
        self.ensure_one()
        self.check_access("read")
        base = self.konstr_rows() if hasattr(self, "konstr_rows") else {
            "rows": [], "products": 0, "weight_kg": 0.0, "cost": 0.0,
            "can_write": self.has_access("write"),
        }
        locked_map = self._pmk_locked_product_sources()
        rows = []
        max_num = 0
        total_weight = float(base.get("weight_kg") or 0.0)
        total_cost = float(base.get("cost") or 0.0)
        total_products = int(base.get("products") or 0)

        for r in base.get("rows") or []:
            row = dict(r)
            if row.get("kind") == "product":
                max_num = max(max_num, int(row.get("number") or 0))
                pid_str = (row.get("id") or "")
                pid = int(pid_str[1:]) if pid_str.startswith("p") and pid_str[1:].isdigit() else 0
                if pid in locked_map:
                    row["locked"] = True
                    row["lock_source"] = locked_map[pid]
            else:
                parent_str = (row.get("parent") or "")
                pid = int(parent_str[1:]) if parent_str.startswith("p") and parent_str[1:].isdigit() else 0
                if pid in locked_map:
                    row["locked"] = True
                    row["lock_source"] = locked_map[pid]
            rows.append(row)

        # Добавляем вентзонты (только просмотр 🔒) в том же табличном формате
        if "vent_order_ids" in self._fields:
            vent_settings = self.env["pmk.vent.settings"].sudo()._get_current(
                self.date or fields.Date.context_today(self)
            )
            _lapka_area, lapka_mass, lapka_cost = (
                vent_settings._lapka_metrics(self.date) if vent_settings else (0.0, 0.0, 0.0)
            )
            klepka_cost = vent_settings._klepka_unit_cost(self.date) if vent_settings else 0.0
            lapka_mat = (
                vent_settings.lapka_sheet_id.display_name
                if vent_settings and vent_settings.lapka_sheet_id
                else "Лист (лапки)"
            )
            lapka_w = round(vent_settings.lapka_width_mm or 0.0, 1) if vent_settings else 0.0
            lapka_l = round(vent_settings.lapka_length_mm or 0.0, 1) if vent_settings else 0.0
            klepka_mat = (
                vent_settings.klepka_product_id.display_name
                if vent_settings and vent_settings.klepka_product_id
                else "Заклёпка вытяжная"
            )

            from .dobor_invoice_wizard import _dobor_sheet_price_sqm
            spec_day = self.date or fields.Date.context_today(self)
            for hood in self.vent_order_ids.mapped("line_ids").sorted(lambda h: (h.sequence, h.id)):
                max_num += 1
                total_products += 1
                qty = hood.qty or 1
                n_lapki = hood.lapki or 0
                n_klepki = hood.klepki or 0
                w_total = round((getattr(hood, "total_mass_net_kg", 0.0) or 0.0) + n_lapki * lapka_mass * qty, 2)
                w_one = round(w_total / qty, 2) if qty else 0.0
                total_weight += w_total
                pkey = "v%d" % hood.id
                mat_label = (
                    (hood.sheet_id.display_name if hood.sheet_id else "")
                    or hood.material_name
                    or "Лист"
                )
                coat_label = hood.coating_id.name if hood.coating_id else ""
                price_sqm, mps = _dobor_sheet_price_sqm(self.env, hood.sheet_id, hood.coating_id, spec_day)
                metal_ton = round(price_sqm / mps * 1000.0) if (price_sqm > 0 and mps > 0) else 0.0
                try:
                    spec_data = json.loads(hood.spec_json or "{}")
                except (TypeError, ValueError):
                    spec_data = {}
                sheet_m2_one = float(spec_data.get("sheet_1250_m2") or getattr(hood, "metal_net_m2", 0.0) or 0.0)
                hood_sheet_cost = round(sheet_m2_one * price_sqm * qty, 2) if price_sqm > 0 else 0.0
                hood_total_cost = round(hood_sheet_cost + n_lapki * lapka_cost * qty + n_klepki * klepka_cost * qty, 2)
                hood_price_unit = round(hood.price_unit or 0.0)
                hood_price_ton = round(hood_price_unit * 1000.0 / w_one) if (hood_price_unit > 0 and w_one > 0) else 0.0
                rows.append({
                    "id": pkey,
                    "kind": "product",
                    "number": max_num,
                    "name": "Зонт %s" % (hood.hood_label or hood.display_name or ""),
                    "product_qty": qty,
                    "price": hood_price_unit,
                    "price_ton": hood_price_ton,
                    "weight_one": w_one,
                    "weight_total": w_total,
                    "cost": hood_total_cost,
                    "locked": True,
                    "lock_source": "Вентзонты",
                })
                for idx, part in enumerate(spec_data.get("parts") or [], 1):
                    sz = part.get("size_mm") or []
                    p_qty = part.get("qty") or 1
                    area_each = float(part.get("area_m2_each") or 0.0)
                    p_w_one = round(area_each * mps, 2) if (area_each and mps) else 0.0
                    p_w_tot = round(p_w_one * p_qty * qty, 2)
                    p_cost = round(area_each * p_qty * qty * price_sqm, 2) if (area_each and price_sqm) else 0.0
                    rows.append({
                        "id": "vd%d_%d" % (hood.id, idx),
                        "parent": pkey,
                        "kind": "detail",
                        "pos": part.get("name") or ("Деталь %d" % idx),
                        "name": mat_label,
                        "label": "",
                        "is_sheet": True,
                        "no_length": False,
                        "width": round(float(sz[0]), 1) if len(sz) >= 1 and sz[0] else 0,
                        "length_mm": round(float(sz[1]), 1) if len(sz) >= 2 and sz[1] else 0,
                        "qty": p_qty,
                        "qty_total": p_qty * qty,
                        "grade": coat_label,
                        "weight_one": p_w_one,
                        "weight_total": p_w_tot,
                        "cost": p_cost,
                        "metal_ton": metal_ton,
                        "locked": True,
                        "lock_source": "Вентзонты",
                    })
                if n_lapki:
                    holes = spec_data.get("lapki_holes_d7")
                    rows.append({
                        "id": "vd%d_lapki" % hood.id,
                        "parent": pkey,
                        "kind": "detail",
                        "pos": "Лапки",
                        "name": lapka_mat,
                        "label": ("отв. Ø7 — %d шт" % holes) if holes else "",
                        "is_sheet": True,
                        "no_length": False,
                        "width": lapka_w,
                        "length_mm": lapka_l,
                        "qty": n_lapki,
                        "qty_total": n_lapki * qty,
                        "grade": "",
                        "weight_one": round(lapka_mass, 3),
                        "weight_total": round(lapka_mass * n_lapki * qty, 2),
                        "cost": round(lapka_cost * n_lapki * qty, 2),
                        "metal_ton": 0.0,
                        "locked": True,
                        "lock_source": "Вентзонты",
                    })
                if n_klepki:
                    rows.append({
                        "id": "vd%d_klepki" % hood.id,
                        "parent": pkey,
                        "kind": "detail",
                        "pos": "Заклёпки",
                        "name": klepka_mat,
                        "label": "метиз",
                        "is_sheet": False,
                        "no_length": True,
                        "width": 0,
                        "length_mm": 0,
                        "qty": n_klepki,
                        "qty_total": n_klepki * qty,
                        "grade": "",
                        "weight_one": 0.0,
                        "weight_total": 0.0,
                        "cost": round(klepka_cost * n_klepki * qty, 2),
                        "metal_ton": 0.0,
                        "locked": True,
                        "lock_source": "Вентзонты",
                    })

        # Добавляем доборные элементы (только просмотр 🔒)
        if "dobor_order_ids" in self._fields:
            from .dobor_invoice_wizard import _dobor_invoice_name, _dobor_sheet_price_sqm
            _day = fields.Date.context_today(self)
            for dline in self.dobor_order_ids.mapped("line_ids").sorted(lambda d: (d.sequence, d.id)):
                max_num += 1
                total_products += 1
                qty = dline.qty or 1
                w_total = round(getattr(dline, "weight_total", 0.0) or 0.0, 2)
                w_one = round(getattr(dline, "weight_one", 0.0) or 0.0, 2)
                total_weight += w_total
                pkey = "b%d" % dline.id
                sheet_label = dline.sheet_id.display_name if dline.sheet_id else "Лист"
                coat_label = dline.coating_id.name if dline.coating_id else ""
                p_sqm, mps = _dobor_sheet_price_sqm(self.env, dline.sheet_id, dline.coating_id, _day)
                d_area = float(getattr(dline, "area_total", 0.0) or 0.0) or (
                    float(dline.developed_width or 0.0) * float(dline.plank_length or 0.0) * float(qty) / 1e6
                )
                d_cost = round(d_area * p_sqm, 2) if (p_sqm > 0 and d_area > 0) else 0.0
                d_ton = round(p_sqm / mps * 1000.0, 2) if (p_sqm > 0 and mps > 0) else 0.0
                total_cost += d_cost
                full_name = _dobor_invoice_name(
                    dline.title, dline.developed_width or 0.0, dline.plank_length or 2500.0,
                    dline.sheet_id, dline.coating_id,
                )
                rows.append({
                    "id": pkey,
                    "kind": "product",
                    "number": max_num,
                    "name": full_name,
                    "product_qty": qty,
                    "price": round(dline.price_unit or 0.0, 2),
                    "price_ton": 0.0,
                    "weight_one": w_one,
                    "weight_total": w_total,
                    "cost": d_cost,
                    "locked": True,
                    "lock_source": "Доборка",
                })
                rows.append({
                    "id": "bd%d_1" % dline.id,
                    "parent": pkey,
                    "kind": "detail",
                    "pos": "Развёртка",
                    "name": sheet_label,
                    "label": ("%d гиб." % dline.bends) if dline.bends else "",
                    "is_sheet": True,
                    "no_length": False,
                    "width": round(dline.developed_width or 0.0, 1),
                    "length_mm": round(dline.plank_length or 0.0, 1),
                    "qty": 1,
                    "qty_total": qty,
                    "grade": coat_label,
                    "weight_one": w_one,
                    "weight_total": w_total,
                    "cost": d_cost,
                    "metal_ton": d_ton,
                    "locked": True,
                    "lock_source": "Доборка",
                })

        return {
            "rows": rows,
            "products": total_products,
            "weight_kg": round(total_weight, 1),
            "cost": round(total_cost, 2),
            "can_write": self.has_access("write"),
        }

    def pmk_calc_unified_call(self, method_name, args=None):
        """Выполнить мутацию konstr_* для редактируемой строки и вернуть обновлённую
        общую таблицу pmk_calc_unified_rows() за 1 RPC (с защитой locked-строк)."""
        self.ensure_one()
        allowed = {
            "konstr_save_row",
            "konstr_save_prices",
            "konstr_insert_rows",
            "konstr_delete_row",
            "konstr_duplicate_row",
            "konstr_add_product",
            "konstr_set_position",
            "konstr_move_row",
            "konstr_set_grade_option",
        }
        if method_name not in allowed:
            raise UserError(_("Недопустимая операция: %s") % method_name)
        call_args = list(args or [])
        # Защита от правки строк из калькуляторов
        if call_args and isinstance(call_args[0], str):
            row_key = call_args[0]
            if row_key.startswith(("v", "b")):
                raise UserError(_("Позиции из калькуляторов редактируются только в своём калькуляторе."))
            locked_map = self._pmk_locked_product_sources()
            if locked_map:
                if row_key.startswith("p") and row_key[1:].isdigit() and int(row_key[1:]) in locked_map:
                    raise UserError(_("Позиции из калькулятора «%s» нельзя редактировать вручную.") % locked_map[int(row_key[1:])])
                if row_key.startswith("d") and row_key[1:].isdigit():
                    line = self.env["pmk.metal.spec.line"].browse(int(row_key[1:]))
                    if line.exists() and line.product_id.id in locked_map:
                        raise UserError(_("Детали из калькулятора «%s» нельзя редактировать вручную.") % locked_map[line.product_id.id])
        getattr(self, method_name)(*call_args)
        return self.pmk_calc_unified_rows()

    def pmk_metal_purchase_tab(self):
        """Сводка «Металл к закупке» с оптимизатором закупа:
        перебор стандартных форматов листа (1250×2500 / 1500×3000 / 1500×6000 / 2000×6000),
        длин хлыстов проката (6 / 9 / 11,7 / 12 м) и бухты/листов для тонколиста
        с расчётом % обрези, веса закупки, реальной цены поставщика и разницы в ₽."""
        import math
        from odoo.addons.pmk_calc.models.sheeting import plan_group, compact_pack, iter_placements
        from .dobor_invoice_wizard import _dobor_sheet_price_sqm

        try:
            from odoo.addons.pmk_cut.models.cutting import cut_plan
        except ImportError:
            cut_plan = None

        try:
            from odoo.addons.pmk_vent_nest.models.nest_material import color_key as _vent_color_key
        except ImportError:
            def _vent_color_key(c):
                return str(c or "").strip().lower()

        self.ensure_one()
        self.check_access("read")

        # Индекс уже посчитанных материалов раскроя зонтов (pmk.vent.nest.material)
        vent_nest_map = {}
        if "vent_order_ids" in self._fields:
            for vo in self.vent_order_ids:
                if "nest_material_ids" not in vo._fields:
                    continue
                for nm in vo.nest_material_ids:
                    if not nm.sves_json:
                        continue
                    vkey = (_vent_color_key(nm.color), round(float(nm.thickness or 0.0), 2))
                    vent_nest_map[vkey] = nm

        def _estimate_joint_coil(parts):
            """Совместная быстрая прикидка расхода бухты 1250 (длина листов до 3000 кратно 50 мм)."""
            if not parts:
                return 0.0, []
            packed = compact_pack(1250, 3000, parts, kerf_mm=2.0, edge_mm=2.0)
            if not packed or not packed.get("sheets"):
                pg = plan_group(1250, 3000, parts, kerf_mm=2.0, edge_mm=2.0, joint=True)
                n_s = int(pg.get("sheets") or 0)
                return round(n_s * 3.0, 2), [3000] * n_s
            by_sheet = {}
            for num, _k, x, y, w, l in iter_placements(1250, 3000, packed, kerf_mm=2.0, edge_mm=2.0):
                by_sheet[num] = max(by_sheet.get(num, 0.0), y + l + 2.0)
            lengths = [min(3000, int(math.ceil(mx / 50.0) * 50)) for _, mx in sorted(by_sheet.items())]
            return round(sum(lengths) / 1000.0, 2), lengths

        day = self.date or fields.Date.context_today(self)
        try:
            saved_choices = json.loads(self.pmk_buy_choices_json or "{}")
            if not isinstance(saved_choices, dict):
                saved_choices = {}
        except (TypeError, ValueError):
            saved_choices = {}

        def _find_supplier_info(tmpl):
            if not tmpl or not hasattr(tmpl, "_pmk_find_seller"):
                return "", 0.0, ""
            seller = tmpl._pmk_find_seller(day)
            if not seller:
                return "", 0.0, ""
            sname = seller.partner_id.name or ""
            return sname, float(seller.price_discounted or 0.0), ""

        buckets = {}

        def _get_bucket(bkey, group, kind, name, grade):
            b = buckets.get(bkey)
            if not b:
                b = {
                    "key": "|".join(str(x) for x in bkey),
                    "group": group,
                    "kind": kind,
                    "name": name,
                    "grade": grade or "",
                    "coil_m": 0.0,
                    "length_m": 0.0,
                    "qty_pcs": 0,
                    "area_m2": 0.0,
                    "weight_kg": 0.0,       # чистый вес деталей
                    "buy_weight_kg": 0.0,   # вес к закупке (целые листы/хлысты)
                    "price_unit": 0.0,
                    "price_uom": "",
                    "price_sqm": 0.0,
                    "price_ton": 0.0,
                    "mass_per_sqm": 0.0,
                    "mass_per_meter": 0.0,
                    "cost": 0.0,
                    "supplier": "",
                    "no_price": False,
                    "usages": [],
                    "_sheet_parts": [],
                    "_linear_parts": [],
                    "_sheet_rec": None,
                    "_coating_rec": None,
                    "_profile_rec": None,
                    "_product_rec": None,
                }
                buckets[bkey] = b
            return b

        # 1. Детали конструкционного расчёта (конструкции, закладные, болты, колодцы)
        for prod in self.product_ids.sorted(lambda p: (p.sequence, p.id)):
            p_qty = prod.qty or 1
            for line in prod.line_ids.sorted(lambda l: (l.sequence, l.id)):
                item = (
                    line.profile_id if line.calc_mode == "linear"
                    else line.sheet_id if line.calc_mode == "sheet"
                    else line.fastener_id if line.calc_mode == "fastener"
                    else line.paint_id
                )
                name = (item.display_name if item else None) or getattr(line, "pmk_text", None) or line.detail_name or ""
                if not name:
                    continue
                grade = line.grade_id.display_name if line.grade_id else (getattr(line, "pmk_grade_text", None) or "")
                kind_map = {
                    "linear": ("linear", "Прокат"),
                    "sheet": ("sheet", "Лист"),
                    "fastener": ("fastener", "Метизы"),
                    "paint": ("paint", "Покрытие"),
                }
                grp, klabel = kind_map.get(line.calc_mode, ("linear", "Прокат"))
                b = _get_bucket((grp, name, grade), grp, klabel, name, grade)
                if item and not b["_product_rec"]:
                    b["_product_rec"] = item

                # Вес и стоимость строки заданы на одно изделие, как и её количество.
                w_kg = float(line.weight_total or 0.0) * p_qty
                c_rub = float(line.cost_fact_total or 0.0) * p_qty
                b["weight_kg"] += w_kg
                b["cost"] += c_rub

                if line.calc_mode == "linear":
                    qty_tot = int((line.qty or 0) * p_qty)
                    len_mm = float(line.length_mm or 0.0)
                    b["length_m"] += (len_mm / 1000.0) * qty_tot
                    if len_mm > 0 and qty_tot > 0:
                        b["_linear_parts"].append({
                            "length": len_mm,
                            "qty": qty_tot,
                            "name": line.detail_name or prod.name or "Деталь",
                        })
                    if line.profile_id:
                        b["_profile_rec"] = line.profile_id
                        if not b["mass_per_meter"] and line.profile_id.mass_per_meter:
                            b["mass_per_meter"] = float(line.profile_id.mass_per_meter)
                        if not b["supplier"] and line.profile_id.product_tmpl_id:
                            sname, _, _ = _find_supplier_info(line.profile_id.product_tmpl_id)
                            if sname:
                                b["supplier"] = sname
                    u_desc = "%s мм × %d шт" % (int(round(len_mm)), qty_tot)
                elif line.calc_mode == "sheet":
                    qty_tot = int((line.qty or 0) * p_qty)
                    a_mm = float(line.a_mm or 0.0)
                    b_mm = float(line.b_mm or 0.0)
                    area = (a_mm * b_mm / 1e6) * qty_tot
                    b["area_m2"] += area
                    if a_mm > 0 and b_mm > 0 and qty_tot > 0:
                        b["_sheet_parts"].append((f"l{line.id}", a_mm, b_mm, qty_tot))
                    if line.sheet_id:
                        b["_sheet_rec"] = line.sheet_id
                        if not b["mass_per_sqm"] and line.sheet_id.mass_per_sqm:
                            b["mass_per_sqm"] = float(line.sheet_id.mass_per_sqm)
                        if not b["supplier"] and line.sheet_id.product_tmpl_id:
                            sname, _, _ = _find_supplier_info(line.sheet_id.product_tmpl_id)
                            if sname:
                                b["supplier"] = sname
                    u_desc = "%s×%s мм × %d шт" % (int(round(a_mm)), int(round(b_mm)), qty_tot)
                elif line.calc_mode == "fastener":
                    pcs = int((line.qty or 0) * p_qty)
                    b["qty_pcs"] += pcs
                    u_desc = "%d шт" % pcs
                else:
                    area = float(line.area_m2 or 0.0) * (line.qty or 0) * p_qty
                    b["area_m2"] += area
                    u_desc = "%.2f м²" % area

                if "price_state" in line._fields and line.price_state == "no_price":
                    b["no_price"] = True
                if not b["price_ton"] and "price_per_ton" in line._fields and line.price_per_ton:
                    b["price_ton"] = float(line.price_per_ton)
                if not b["supplier"] and "supplier_name" in line._fields and line.supplier_name:
                    b["supplier"] = line.supplier_name

                b["usages"].append({
                    "product": prod.name or "Изделие",
                    "detail": line.detail_name or "",
                    "desc": u_desc,
                    "weight_kg": round(w_kg, 1),
                })

        # 2. Вентзонты (тонколист + лапки + заклёпки)
        if "vent_order_ids" in self._fields:
            vent_settings = self.env["pmk.vent.settings"].sudo()._get_current(day)
            _la, lapka_mass, lapka_cost = (
                vent_settings._lapka_metrics(day) if vent_settings else (0.0, 0.0, 0.0)
            )
            klepka_cost = vent_settings._klepka_unit_cost(day) if vent_settings else 0.0
            lapka_sheet = vent_settings.lapka_sheet_id if vent_settings else False
            lapka_mat = lapka_sheet.display_name if lapka_sheet else "Лист гладкий 3 мм"
            klepka_tmpl = vent_settings.klepka_product_id if vent_settings else False
            klepka_mat = klepka_tmpl.display_name if klepka_tmpl else "Заклёпка вытяжная"

            for hood in self.vent_order_ids.mapped("line_ids").sorted(lambda h: (h.sequence, h.id)):
                qty = hood.qty or 1
                sname = (hood.sheet_id.display_name if hood.sheet_id else "") or hood.material_name or "Лист (зонты)"
                coat = hood.coating_id.name if hood.coating_id else ""
                b = _get_bucket(("sheet_vent", sname, coat), "sheet", "Лазер · зонты", sname, coat)
                b["station"] = "vent_laser"
                coil_m = float(getattr(hood, "total_sheet_1250_m", 0.0) or 0.0)
                w_kg = float(getattr(hood, "total_mass_net_kg", 0.0) or 0.0)
                b["coil_m"] += coil_m
                b["area_m2"] += coil_m * 1.25
                b["weight_kg"] += w_kg
                if hood.sheet_id:
                    b["_sheet_rec"] = hood.sheet_id
                    if hood.sheet_id.mass_per_sqm:
                        b["mass_per_sqm"] = float(hood.sheet_id.mass_per_sqm)
                if hood.coating_id:
                    b["_coating_rec"] = hood.coating_id
                # Добавляем реальные детали зонта для 2D-раскладки по листам
                try:
                    sdata = json.loads(hood.spec_json or "{}")
                except (TypeError, ValueError):
                    sdata = {}
                for idx, part in enumerate(sdata.get("parts") or [], 1):
                    sz = part.get("size_mm") or []
                    pq = int((part.get("qty") or 1) * qty)
                    if len(sz) >= 2 and sz[0] and sz[1] and pq > 0:
                        b["_sheet_parts"].append((f"v{hood.id}_{idx}", float(sz[0]), float(sz[1]), pq))

                b["usages"].append({
                    "product": "Зонт %s" % (hood.hood_label or hood.display_name or ""),
                    "detail": "%d шт" % qty,
                    "desc": "%.2f пог. м (1250)" % coil_m,
                    "weight_kg": round(w_kg, 1),
                })

                # Лапки
                n_lapki = (hood.lapki or 0) * qty
                if n_lapki:
                    bl = _get_bucket(("sheet", lapka_mat, ""), "sheet", "Лист", lapka_mat, "")
                    lw = lapka_mass * n_lapki
                    lc = lapka_cost * n_lapki
                    lw_mm = float(vent_settings.lapka_width_mm or 30.0) if vent_settings else 30.0
                    ll_mm = float(vent_settings.lapka_length_mm or 400.0) if vent_settings else 400.0
                    bl["area_m2"] += (lw_mm * ll_mm / 1e6) * n_lapki
                    bl["weight_kg"] += lw
                    bl["cost"] += lc
                    bl["_sheet_parts"].append((f"lap{hood.id}", lw_mm, ll_mm, n_lapki))
                    if lapka_sheet:
                        bl["_sheet_rec"] = lapka_sheet
                        if lapka_sheet.mass_per_sqm:
                            bl["mass_per_sqm"] = float(lapka_sheet.mass_per_sqm)
                        if not bl["supplier"] and lapka_sheet.product_tmpl_id:
                            sn, _, _ = _find_supplier_info(lapka_sheet.product_tmpl_id)
                            if sn:
                                bl["supplier"] = sn
                    bl["usages"].append({
                        "product": "Зонт %s" % (hood.hood_label or hood.display_name or ""),
                        "detail": "Лапки",
                        "desc": "%d шт (%g×%g мм)" % (n_lapki, lw_mm, ll_mm),
                        "weight_kg": round(lw, 1),
                    })

                # Заклёпки
                n_klepki = (hood.klepki or 0) * qty
                if n_klepki:
                    bk = _get_bucket(("fastener", klepka_mat, ""), "fastener", "Метизы", klepka_mat, "")
                    if klepka_tmpl and not bk["_product_rec"]:
                        bk["_product_rec"] = klepka_tmpl
                    bk["qty_pcs"] += n_klepki
                    bk["cost"] += klepka_cost * n_klepki
                    if klepka_cost and not bk["price_unit"]:
                        bk["price_unit"] = round(klepka_cost, 2)
                        bk["price_uom"] = "₽/шт"
                    if klepka_tmpl and not bk["supplier"]:
                        sn, _, _ = _find_supplier_info(klepka_tmpl)
                        if sn:
                            bk["supplier"] = sn
                    bk["usages"].append({
                        "product": "Зонт %s" % (hood.hood_label or hood.display_name or ""),
                        "detail": "Заклёпки",
                        "desc": "%d шт" % n_klepki,
                        "weight_kg": 0.0,
                    })

        # 3. Доборные элементы
        if "dobor_order_ids" in self._fields:
            for dline in self.dobor_order_ids.mapped("line_ids").sorted(lambda d: (d.sequence, d.id)):
                qty = dline.qty or 1
                sname = dline.sheet_id.display_name if dline.sheet_id else "Лист (доборка)"
                coat = dline.coating_id.name if dline.coating_id else ""
                b = _get_bucket(("sheet_dobor", sname, coat), "sheet", "Гильотина · доборка", sname, coat)
                b["station"] = "dobor_guillotine"
                dev_mm = float(dline.developed_width or 0.0)
                plank_mm = float(dline.plank_length or 2500.0)
                b["_max_plank_mm"] = max(b.get("_max_plank_mm", 0.0), plank_mm)
                strips = int(getattr(dline, "strips", 0) or 0)
                if strips <= 0 and dev_mm > 0:
                    strips = max(1, int(1250.0 // dev_mm))
                strips = max(1, strips)
                coil_m = math.ceil(qty / strips) * (plank_mm / 1000.0)
                w_kg = float(getattr(dline, "weight_total", 0.0) or 0.0)
                b["coil_m"] += coil_m
                b["area_m2"] += float(getattr(dline, "area_total", 0.0) or (coil_m * 1.25))
                b["weight_kg"] += w_kg
                if dline.sheet_id:
                    b["_sheet_rec"] = dline.sheet_id
                    if dline.sheet_id.mass_per_sqm:
                        b["mass_per_sqm"] = float(dline.sheet_id.mass_per_sqm)
                if dline.coating_id:
                    b["_coating_rec"] = dline.coating_id
                if dev_mm > 0 and plank_mm > 0:
                    b["_sheet_parts"].append((f"dob{dline.id}", dev_mm, plank_mm, qty))
                b["usages"].append({
                    "product": dline.display_name or dline.title or "Доборка",
                    "detail": "разв. %g мм · %d шт" % (dev_mm, qty),
                    "desc": "%.1f пог. м (1250)" % coil_m,
                    "weight_kg": round(w_kg, 1),
                })

        # 4. Перебор оптимальных вариантов закупа для каждого материала
        items = []
        total_weight_kg = 0.0
        total_cost = 0.0
        no_price_cnt = 0

        for b in buckets.values():
            b["weight_kg"] = round(b["weight_kg"], 1)
            b["area_m2"] = round(b["area_m2"], 2)

            # Подтягиваем прайсовую цену для тонколиста (зонты и доборка)
            if b["group"] == "sheet" and b["coil_m"] > 0 and b["_sheet_rec"]:
                price_sqm, mps = _dobor_sheet_price_sqm(
                    self.env, b["_sheet_rec"], b["_coating_rec"], day
                )
                if mps and not b["mass_per_sqm"]:
                    b["mass_per_sqm"] = float(mps)
                if price_sqm > 0:
                    b["price_sqm"] = float(price_sqm)
                    b["price_unit"] = round(price_sqm, 0)
                    b["price_uom"] = "₽/м²"
                    # Имя поставщика для тонколиста
                    if not b["supplier"]:
                        target = b["_sheet_rec"]
                        if b["_coating_rec"] and (b["_coating_rec"].ral_code or "").strip():
                            painted = self.env["pmk.metal.sheet"].search([
                                ("sheet_type", "ilike", "Окрашен"),
                                ("thickness_mm", "=", target.thickness_mm),
                            ], limit=1)
                            if painted:
                                target = painted
                        if target.product_tmpl_id:
                            sn, _, _ = _find_supplier_info(target.product_tmpl_id)
                            if sn:
                                b["supplier"] = sn

            # Цена за тонну, если есть себестоимость и вес
            if not b["price_ton"] and b["cost"] > 0 and b["weight_kg"] > 0 and b["group"] in ("sheet", "linear"):
                b["price_ton"] = b["cost"] / (b["weight_kg"] / 1000.0)
            if not b["price_unit"] and b["price_ton"] > 0:
                b["price_unit"] = round(b["price_ton"], 0)
                b["price_uom"] = "₽/т"

            options = []
            # ── А. ТОНКОЛИСТ (зонты / доборка): Бухта 1250 vs Лист 1250×2500 vs Лист 1250×2000 ──
            if b["group"] == "sheet" and b["coil_m"] > 0:
                mps = b["mass_per_sqm"] or (b["weight_kg"] / b["area_m2"] if b["area_m2"] > 0 else 5.0)
                net_area = sum(a * l / 1e6 * q for _, a, l, q in b["_sheet_parts"]) or b["area_m2"]
                is_dobor = b.get("station") == "dobor_guillotine"
                is_vent = b.get("station") == "vent_laser"

                # Если для вентзонтов уже посчитан точный раскрой pmk_vent_nest — берём его цифры
                vent_nm = None
                if is_vent and b["_sheet_rec"]:
                    vkey = (_vent_color_key(b["grade"]), round(float(b["_sheet_rec"].thickness_mm or 0.0), 2))
                    vent_nm = vent_nest_map.get(vkey)

                if vent_nm:
                    cur_sves = int(vent_nm.sves or 150)
                    b["vent_nested"] = True
                    b["vent_sves"] = cur_sves
                    b["vent_mat_id"] = vent_nm.id
                    for src_code, opt_code, opt_label in (
                        ("coil", "coil_1250", "Бухта 1250 (свес %d)" % cur_sves),
                        ("stock", "1250x2500", "Склад 1250×2500 (свес %d)" % cur_sves),
                    ):
                        vrow = vent_nm._row(cur_sves, src_code)
                        if not vrow or vrow.get("error") or not vrow.get("kg"):
                            continue
                        v_kg = round(float(vrow["kg"]), 1)
                        v_area = round(v_kg / mps, 1) if mps > 0 else 0.0
                        v_waste = round(max(0.0, (1.0 - net_area / v_area) * 100.0), 1) if v_area > 0 else 0.0
                        v_cost = round(v_area * b["price_sqm"], 0) if b["price_sqm"] > 0 else 0.0
                        v_len_txt = (vrow.get("lengths") or "").strip()
                        v_sheets = int(vrow.get("sheets") or 0)
                        if src_code == "coil":
                            qty_txt = v_len_txt or ("%d л. с бухты" % v_sheets)
                            bmain = "Бухта: %s" % qty_txt
                        else:
                            qty_txt = "%d л." % v_sheets
                            bmain = "%d л. 1250×2500" % v_sheets
                        options.append({
                            "code": opt_code,
                            "label": opt_label,
                            "qty_text": qty_txt,
                            "buy_main": bmain,
                            "buy_sub": "%.1f м² · свес %d мм" % (v_area, cur_sves),
                            "buy_qty": round(v_area / 1.25, 2) if src_code == "coil" else float(v_sheets or 1),
                            "buy_uom_kind": "m" if src_code == "coil" else "sheet",
                            "weight_kg": v_kg,
                            "waste_pct": v_waste,
                            "cost": v_cost,
                        })
                    # По умолчанию выбираем то, что зафиксировано в pmk.vent.nest.material
                    if b["key"] not in saved_choices:
                        saved_choices[b["key"]] = "coil_1250" if vent_nm.choice == "coil" else "1250x2500"
                else:
                    # Вариант 1: Бухта 1250 (для зонтов — совместная 2D-раскладка, не поштучная сумма!)
                    coil_m_eff = b["coil_m"]
                    coil_lengths = []
                    if is_vent and b["_sheet_parts"]:
                        est_m, est_lens = _estimate_joint_coil(b["_sheet_parts"])
                        if est_m > 0:
                            coil_m_eff = est_m
                            coil_lengths = est_lens
                    coil_area = coil_m_eff * 1.25
                    coil_w = round(coil_area * mps, 1)
                    coil_waste = round(max(0.0, (1.0 - net_area / coil_area) * 100.0), 1) if coil_area > 0 else 0.0
                    coil_cost = round(coil_area * b["price_sqm"], 0) if b["price_sqm"] > 0 else 0.0
                    coil_sub = "%.1f м²" % coil_area
                    if is_vent and coil_lengths:
                        coil_sub = "%.1f м² · прикидка (%d л.)" % (coil_area, len(coil_lengths))
                    options.append({
                        "code": "coil_1250",
                        "label": "Бухта 1250",
                        "qty_text": "%.1f пог. м" % coil_m_eff,
                        "buy_main": "%.1f пог. м (бухта 1250)" % coil_m_eff,
                        "buy_sub": coil_sub,
                        "buy_qty": round(coil_m_eff, 2),
                        "buy_uom_kind": "m",
                        "weight_kg": coil_w,
                        "waste_pct": coil_waste,
                        "cost": coil_cost,
                    })

                    # Варианты 2–3: Стандартные листы 1250×2500 и 1250×2000
                    max_plank = float(b.get("_max_plank_mm") or 0.0)
                    for code, sw, sl in (("1250x2500", 1250, 2500), ("1250x2000", 1250, 2000)):
                        if is_dobor:
                            if max_plank > sl:
                                continue
                            n_sh = max(1, math.ceil(b["coil_m"] / (sl / 1000.0)))
                            sh_area = n_sh * (sw * sl / 1e6)
                            waste = round(max(0.0, (1.0 - net_area / sh_area) * 100.0), 1) if sh_area > 0 else 0.0
                        else:
                            fits = all(min(a, l) <= sw and max(a, l) <= sl for _, a, l, _ in b["_sheet_parts"])
                            if not fits:
                                continue
                            if b["_sheet_parts"]:
                                pg = plan_group(sw, sl, b["_sheet_parts"], kerf_mm=2.0, edge_mm=2.0, joint=True)
                                n_sh = int(pg.get("sheets") or 0)
                                util = float(pg.get("utilization_pct") or 0.0)
                                waste = round(max(0.0, 100.0 - util), 1)
                            else:
                                n_sh = max(1, math.ceil(b["coil_m"] / (sl / 1000.0)))
                                sh_area_tot = n_sh * (sw * sl / 1e6)
                                waste = round(max(0.0, (1.0 - net_area / sh_area_tot) * 100.0), 1) if sh_area_tot > 0 else 0.0
                            if n_sh <= 0:
                                continue
                            sh_area = n_sh * (sw * sl / 1e6)
                        sh_w = round(sh_area * mps, 1)
                        sh_cost = round(sh_area * b["price_sqm"], 0) if b["price_sqm"] > 0 else 0.0
                        options.append({
                            "code": code,
                            "label": "%d × %d" % (sw, sl),
                            "qty_text": "%d л." % n_sh,
                            "buy_main": "%d л. %d×%d" % (n_sh, sw, sl),
                            "buy_sub": "%.1f м²" % sh_area,
                            "buy_qty": float(n_sh),
                            "buy_uom_kind": "sheet",
                            "weight_kg": sh_w,
                            "waste_pct": waste,
                            "cost": sh_cost,
                        })

            # ── Б. КОНСТРУКЦИОННЫЙ ЛИСТ (г/к 3 мм, 6 мм и т.д.): перебор ТОЛЬКО реальных форматов из прайсов поставщиков ──
            elif b["group"] == "sheet" and b["_sheet_parts"]:
                import re as _re
                mps = b["mass_per_sqm"] or (b["weight_kg"] / b["area_m2"] if b["area_m2"] > 0 else 23.55)
                # Собираем реально существующие в прайсах поставщиков габариты (из uom: «Лист 1500×3000» и т.п.)
                # и лучшую цену/поставщика для каждого габарита.
                avail_sizes = {}
                sheet_rec = b["_sheet_rec"]
                tmpl = sheet_rec.product_tmpl_id if sheet_rec else False
                if tmpl and tmpl.seller_ids:
                    for si in tmpl.seller_ids:
                        if not si.price or si.price <= 0:
                            continue
                        uom_name = (si.product_uom_id.name or "") if si.product_uom_id else ""
                        m_dim = _re.search(r"(\d{3,4})\s*[×xхXХ*]\s*(\d{3,4})", uom_name)
                        if not m_dim:
                            continue
                        sw, sl = int(m_dim.group(1)), int(m_dim.group(2))
                        if sw > sl:
                            sw, sl = sl, sw
                        code = "%dx%d" % (sw, sl)
                        # si.price — цена за единицу поставщика (1 лист W×L);
                        # si.price_discounted в базе приведена к базовой единице (м²).
                        p_sheet = float(si.price or 0.0)
                        prev = avail_sizes.get(code)
                        if not prev or p_sheet < prev["price_sheet"]:
                            avail_sizes[code] = {
                                "sw": sw,
                                "sl": sl,
                                "price_sheet": p_sheet,
                                "supplier": si.partner_id.name or "",
                            }
                # Если в прайсах вообще нет форматов листа — откат на стандартные г/к (1500×3000, 1500×6000)
                if not avail_sizes:
                    for code, sw, sl in (("1500x3000", 1500, 3000), ("1500x6000", 1500, 6000)):
                        avail_sizes[code] = {"sw": sw, "sl": sl, "price_sheet": 0.0, "supplier": b["supplier"]}

                for code, info in sorted(avail_sizes.items(), key=lambda kv: (kv[1]["sw"] * kv[1]["sl"])):
                    sw, sl = info["sw"], info["sl"]
                    fits = all(min(a, l) <= sw and max(a, l) <= sl for _, a, l, _ in b["_sheet_parts"])
                    if not fits:
                        continue
                    pg = plan_group(sw, sl, b["_sheet_parts"], joint=True)
                    n_sh = int(pg.get("sheets") or 0)
                    if n_sh <= 0:
                        continue
                    sh_area = n_sh * (sw * sl / 1e6)
                    sh_w = round(sh_area * mps, 1)
                    waste = round(max(0.0, 100.0 - float(pg.get("utilization_pct") or 0.0)), 1)
                    if info["price_sheet"] > 0:
                        sh_cost = round(n_sh * info["price_sheet"], 0)
                        p_ton = round(info["price_sheet"] / ((sw * sl / 1e6) * mps / 1000.0), 0) if mps else 0.0
                    elif b["price_ton"] > 0:
                        sh_cost = round((sh_w / 1000.0) * b["price_ton"], 0)
                        p_ton = round(b["price_ton"], 0)
                    else:
                        sh_cost = 0.0
                        p_ton = 0.0
                    options.append({
                        "code": code,
                        "label": "%d × %d" % (sw, sl),
                        "qty_text": "%d л." % n_sh,
                        "buy_main": "%d л. %d×%d" % (n_sh, sw, sl),
                        "buy_sub": "%.2f м²" % sh_area,
                        "buy_qty": float(n_sh),
                        "buy_uom_kind": "sheet",
                        "weight_kg": sh_w,
                        "waste_pct": waste,
                        "cost": sh_cost,
                        "price_ton": p_ton,
                        "supplier": info["supplier"],
                    })

            # ── В. СОРТОВОЙ ПРОКАТ: 1D-перебор длин хлыстов 6 / 9 / 11,7 / 12 м ──
            elif b["group"] == "linear" and b["_linear_parts"] and cut_plan:
                mpm = b["mass_per_meter"] or (b["weight_kg"] / b["length_m"] if b["length_m"] > 0 else 0.0)
                max_part = max(p["length"] for p in b["_linear_parts"])
                for bar_mm, bar_label in ((6000, "6 м"), (9000, "9 м"), (11700, "11,7 м"), (12000, "12 м")):
                    if max_part > bar_mm:
                        continue
                    cp = cut_plan([{"length": bar_mm, "qty": None, "name": bar_label}], b["_linear_parts"], kerf=3.0)
                    bars_used = int(cp.get("bars_used") or 0)
                    if bars_used <= 0:
                        continue
                    tot_m = round(bars_used * (bar_mm / 1000.0), 1)
                    buy_w = round(tot_m * mpm, 1) if mpm else b["weight_kg"]
                    waste = round(max(0.0, (1.0 - b["length_m"] / tot_m) * 100.0), 1) if tot_m > 0 else 0.0
                    bar_cost = round((buy_w / 1000.0) * b["price_ton"], 0) if b["price_ton"] > 0 else 0.0
                    options.append({
                        "code": str(bar_mm),
                        "label": "Хлыст %s" % bar_label,
                        "qty_text": "%d хл." % bars_used,
                        "buy_main": "%d хл. × %s" % (bars_used, bar_label),
                        "buy_sub": "%.1f м (чист. %.1f м)" % (tot_m, b["length_m"]),
                        "buy_qty": round(tot_m, 2),
                        "buy_uom_kind": "m",
                        "weight_kg": buy_w,
                        "waste_pct": waste,
                        "cost": bar_cost,
                    })

            # Помечаем лучший (минимальная цена, при равенстве — минимальный вес / обрезь)
            chosen = None
            if options:
                # При равной цене и весе предпочитаем стандартный лист бухте
                best_opt = min(
                    options,
                    key=lambda o: (
                        o["cost"] if o["cost"] > 0 else 1e18,
                        1 if o.get("code") == "coil_1250" else 0,
                        o["weight_kg"],
                        o["waste_pct"],
                    ),
                )
                best_cost = best_opt["cost"]
                for o in options:
                    o["is_best"] = (o["code"] == best_opt["code"])
                    o["delta_cost"] = round(o["cost"] - best_cost, 0) if (best_cost > 0 and o["cost"] > 0) else 0.0

                wanted_code = saved_choices.get(b["key"])
                chosen = next((o for o in options if o["code"] == wanted_code), None) or best_opt
                b["selected_code"] = chosen["code"]
                b["buy_main"] = chosen["buy_main"]
                b["buy_sub"] = chosen["buy_sub"]
                b["waste_pct"] = chosen["waste_pct"]
                b["is_best"] = chosen["is_best"]
                b["buy_weight_kg"] = chosen["weight_kg"]
                if chosen.get("price_ton"):
                    b["price_unit"] = chosen["price_ton"]
                    b["price_uom"] = "₽/т"
                if chosen.get("supplier"):
                    b["supplier"] = chosen["supplier"]
                if chosen["cost"] > 0:
                    b["cost"] = chosen["cost"]
            else:
                b["selected_code"] = ""
                b["waste_pct"] = 0.0
                b["is_best"] = True
                b["buy_weight_kg"] = b["weight_kg"]
                if b["group"] == "fastener":
                    b["buy_main"] = "%d шт" % b["qty_pcs"]
                    b["buy_sub"] = ""
                elif b["group"] == "linear":
                    b["buy_main"] = "%.1f м" % b["length_m"] if b["length_m"] else "%.1f кг" % b["weight_kg"]
                    b["buy_sub"] = ""
                else:
                    b["buy_main"] = "%.2f м²" % b["area_m2"] if b["area_m2"] else "%.1f кг" % b["weight_kg"]
                    b["buy_sub"] = ""

            b["options"] = options
            b["cost"] = round(b["cost"], 2)
            if b["cost"] <= 0 and not b["price_unit"]:
                b["no_price"] = True
            total_weight_kg += (b["buy_weight_kg"] or b["weight_kg"])
            total_cost += b["cost"]
            if b["no_price"]:
                no_price_cnt += 1

            # Сохраняем product_id (product.product) для 1-в-1 переноса в «Заявку на металл»
            prod_id = False
            for cand in (b.get("_product_rec"), b.get("_sheet_rec"), b.get("_profile_rec")):
                if not cand:
                    continue
                if cand._name == "product.product":
                    prod_id = cand.id
                    break
                if cand._name == "product.template" and cand.product_variant_id:
                    prod_id = cand.product_variant_id.id
                    break
                if "product_id" in cand._fields and cand.product_id:
                    prod_id = cand.product_id.id
                    break
                if "product_tmpl_id" in cand._fields and cand.product_tmpl_id and cand.product_tmpl_id.product_variant_id:
                    prod_id = cand.product_tmpl_id.product_variant_id.id
                    break
            b["product_id"] = prod_id

            # Убираем внутренние служебные ключи перед отправкой в JSON
            for priv in ("_sheet_parts", "_linear_parts", "_sheet_rec", "_coating_rec", "_profile_rec", "_product_rec", "_max_plank_mm"):
                b.pop(priv, None)

            items.append(b)

        order_grp = {"sheet": 0, "linear": 1, "fastener": 2, "paint": 3}
        items.sort(key=lambda r: (order_grp.get(r["group"], 9), -(r["buy_weight_kg"] or r["weight_kg"]), r["name"]))

        # Подсказка об автообъединении совпавших позиций (лазер зонтов + гильотина доборки)
        merge_groups = {}
        for it in items:
            if it["group"] == "sheet" and it.get("selected_code"):
                mkey = (it["name"], it["grade"], it["selected_code"])
                merge_groups.setdefault(mkey, []).append(it)
        merged_notes = []
        for (mname, mgrade, _mcode), grp_items in merge_groups.items():
            if len(grp_items) < 2:
                continue
            parts_txt = " + ".join("%s (%s)" % (x["buy_main"], x["kind"]) for x in grp_items)
            tot_w = round(sum(x["buy_weight_kg"] or x["weight_kg"] for x in grp_items), 1)
            tot_c = round(sum(x["cost"] or 0.0 for x in grp_items), 0)
            label = "%s%s" % (mname, (" · " + mgrade) if mgrade else "")
            merged_notes.append({
                "label": label,
                "breakdown": parts_txt,
                "weight_kg": tot_w,
                "cost": tot_c,
            })

        return {
            "spec_id": self.id,
            "spec_name": self.name or "",
            "total_items": len(items),
            "total_weight_t": round(total_weight_kg / 1000.0, 3),
            "total_weight_kg": round(total_weight_kg, 1),
            "total_cost": round(total_cost, 2),
            "no_price_count": no_price_cnt,
            "items": items,
            "merged_notes": merged_notes,
        }

    # ─── Вкладка «Раскрой» (перед «Металл») ──────────────────────────────
    def pmk_cutting_tab(self):
        """Данные для вкладки «Раскрой» внутри счёта:
        1) 1D прокат (карты хлыстов из pmk_cut.cut_plan)
        2) 2D лист и пластины (SVG-карты из pmk_calc.sheeting.group_drawings)
        3) Гильотина · доборка (сравнение стандарт/бухта + карты из pmk.dobor.order.cut_html)
        4) Лазер · вентзонты (матрица свес × склад/бухта из pmk_vent_nest + запуск в фоне)
        """
        import math
        from odoo.addons.pmk_calc.models.sheeting import group_drawings
        try:
            from odoo.addons.pmk_cut.models.cutting import cut_plan
        except ImportError:
            cut_plan = None

        self.ensure_one()
        self.check_access("read")

        # Берём уже рассчитанные опции и выбранные форматы из «Металл» (единый источник правды)
        metal = self.pmk_metal_purchase_tab()
        items_by_key = {it["key"]: it for it in (metal.get("items") or [])}

        # Палитра для раскраски деталей на 2D SVG-картах
        palette = [
            "#3b82f6", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899",
            "#06b6d4", "#84cc16", "#f97316", "#6366f1", "#14b8a6",
        ]

        # ── 1. Собираем детали 1D проката и 2D листа из конструкций/закладных/лапок ──
        linear_parts_map = {}
        sheet_parts_map = {}
        sheet_labels_map = {}

        for prod in self.product_ids.sorted(lambda p: (p.sequence, p.id)):
            p_qty = prod.qty or 1
            for line in prod.line_ids.sorted(lambda l: (l.sequence, l.id)):
                grade = line.grade_id.display_name if line.grade_id else (getattr(line, "pmk_grade_text", None) or "")
                if line.calc_mode == "linear":
                    name = (line.profile_id.display_name if line.profile_id else None) or getattr(line, "pmk_text", None) or line.detail_name or "—"
                    l_mm = float(line.length_mm or 0.0)
                    qty_tot = int((line.qty or 0) * p_qty)
                    if l_mm > 0 and qty_tot > 0:
                        k = "linear|%s|%s" % (name, grade)
                        linear_parts_map.setdefault(k, []).append({
                            "length": l_mm,
                            "qty": qty_tot,
                            "name": "%s (%s)" % (line.detail_name or "Деталь", prod.name or ""),
                        })
                elif line.calc_mode == "sheet":
                    name = (line.sheet_id.display_name if line.sheet_id else None) or getattr(line, "pmk_text", None) or line.detail_name or "—"
                    a_mm = float(line.a_mm or 0.0)
                    b_mm = float(line.b_mm or 0.0)
                    qty_tot = int((line.qty or 0) * p_qty)
                    if a_mm > 0 and b_mm > 0 and qty_tot > 0:
                        k = "sheet|%s|%s" % (name, grade)
                        pkey = "L%s" % line.id
                        sheet_parts_map.setdefault(k, []).append((pkey, a_mm, b_mm, qty_tot))
                        sheet_labels_map.setdefault(k, {})[pkey] = {
                            "label": line.detail_name or (prod.name or "Деталь"),
                            "product": prod.name or "",
                            "size": "%d×%d" % (int(round(a_mm)), int(round(b_mm))),
                            "qty": qty_tot,
                        }

        # Добавляем лапки вентзонтов в 2D лист
        if "vent_order_ids" in self._fields:
            day = self.date or fields.Date.context_today(self)
            vent_settings = self.env["pmk.vent.settings"].sudo()._get_current(day)
            lapka_sheet = vent_settings.lapka_sheet_id if vent_settings else False
            lapka_mat = lapka_sheet.display_name if lapka_sheet else "Лист гладкий 3 мм"
            lw_mm = float(vent_settings.lapka_width_mm or 30.0) if vent_settings else 30.0
            ll_mm = float(vent_settings.lapka_length_mm or 400.0) if vent_settings else 400.0
            total_lapki = sum((h.lapki or 0) * (h.qty or 1) for h in self.vent_order_ids.mapped("line_ids"))
            if total_lapki > 0:
                k = "sheet|%s|" % lapka_mat
                pkey = "lapki"
                sheet_parts_map.setdefault(k, []).append((pkey, lw_mm, ll_mm, total_lapki))
                sheet_labels_map.setdefault(k, {})[pkey] = {
                    "label": "Лапки зонтов",
                    "product": "Вентзонты",
                    "size": "%d×%d" % (int(round(lw_mm)), int(round(ll_mm))),
                    "qty": total_lapki,
                }

        # ── 1D прокат: строим карты хлыстов ──
        linear_items = []
        for k, parts in linear_parts_map.items():
            it = items_by_key.get(k)
            if not it or not cut_plan:
                continue
            sel_code = it.get("selected_code") or "6000"
            try:
                bar_mm = int(float(sel_code))
            except (TypeError, ValueError):
                bar_mm = 6000
            cp = cut_plan([{"length": bar_mm, "qty": None, "name": "%g м" % (bar_mm / 1000.0)}], parts, kerf=3.0)
            from collections import Counter as _Counter
            len_color_map = {}
            patterns = []
            for p in cp.get("patterns") or []:
                st_len = float(p["stock_length"] or bar_mm)
                pieces = [int(round(x)) for x in (p["pieces"] or [])]
                leftover = max(0, int(round(p["leftover"] or 0)))
                # Группируем одинаковые заготовки на хлысте: вместо 35 узких полосок — один блок «330×35»
                grouped = sorted(_Counter(pieces).items(), key=lambda kv: -kv[0])
                segs = []
                formula_parts = []
                for pc_len, pc_qty in grouped:
                    if pc_len not in len_color_map:
                        len_color_map[pc_len] = palette[len(len_color_map) % len(palette)]
                    tot_l = pc_len * pc_qty
                    lbl = ("%d×%d" % (pc_len, pc_qty)) if pc_qty > 1 else str(pc_len)
                    formula_parts.append(lbl)
                    segs.append({
                        "length": pc_len,
                        "qty": pc_qty,
                        "total_length": tot_l,
                        "label": lbl,
                        "pct": round(tot_l / st_len * 100.0, 2) if st_len else 0.0,
                        "color": len_color_map[pc_len],
                    })
                patterns.append({
                    "stock_length": int(round(st_len)),
                    "count": int(p["count"]),
                    "pieces": pieces,
                    "segments": segs,
                    "formula": " + ".join(formula_parts),
                    "has_narrow": any(s["pct"] < 7.0 for s in segs),
                    "leftover": leftover,
                    "leftover_pct": round(leftover / st_len * 100.0, 2) if st_len else 0.0,
                })
            linear_items.append({
                "key": k,
                "name": it["name"],
                "grade": it["grade"],
                "selected_code": sel_code,
                "options": it.get("options") or [],
                "bars_used": int(cp.get("bars_used") or 0),
                "bar_mm": bar_mm,
                "waste_pct": it.get("waste_pct", 0.0),
                "buy_main": it.get("buy_main", ""),
                "buy_weight_kg": it.get("buy_weight_kg", 0.0),
                "cost": it.get("cost", 0.0),
                "patterns": patterns,
            })

        # ── 2D лист и пластины: строим SVG-карты раскроя ──
        sheet_items = []
        for k, parts in sheet_parts_map.items():
            it = items_by_key.get(k)
            if not it:
                continue
            sel_code = it.get("selected_code") or ""
            sw, sl = 1500, 3000
            if "x" in sel_code:
                try:
                    sw, sl = [int(x) for x in sel_code.split("x", 1)]
                except (TypeError, ValueError):
                    sw, sl = 1500, 3000
            gd = group_drawings(sw, sl, parts, joint=True, max_sheets=8)
            labels = sheet_labels_map.get(k, {})
            color_map = {}
            legend = []
            for idx_p, (pkey, _a, _b, _q) in enumerate(parts):
                col = palette[idx_p % len(palette)]
                color_map[pkey] = col
                meta = labels.get(pkey, {})
                legend.append({
                    "key": pkey,
                    "label": meta.get("label", pkey),
                    "size": meta.get("size", ""),
                    "qty": meta.get("qty", _q),
                    "color": col,
                })
            drawings = []
            for d in gd.get("drawings") or []:
                rects = []
                counts_on_sheet = {}
                for pkey, x, y, w, l in d.get("rects") or []:
                    meta = labels.get(pkey, {})
                    counts_on_sheet[pkey] = counts_on_sheet.get(pkey, 0) + 1
                    rects.append({
                        "key": pkey,
                        "x": round(y, 1),
                        "y": round(x, 1),
                        "w": round(l, 1),
                        "h": round(w, 1),
                        "cx": round(y + l / 2.0, 1),
                        "cy": round(x + w / 2.0, 1),
                        "show_text": (l >= 140 and w >= 70),
                        "font_size": round(max(24.0, min(56.0, min(l / 5.5, w * 0.48))), 1),
                        "short_label": meta.get("size", ""),
                        "color": color_map.get(pkey, "#3b82f6"),
                        "title": "%s (%s мм)" % (meta.get("label", pkey), meta.get("size", "")),
                    })
                sheet_legend = []
                for pkey, cnt_sh in counts_on_sheet.items():
                    meta = labels.get(pkey, {})
                    sheet_legend.append({
                        "key": pkey,
                        "label": meta.get("label", pkey),
                        "size": meta.get("size", ""),
                        "qty_on_sheet": cnt_sh,
                        "qty_total": meta.get("qty", cnt_sh),
                        "color": color_map.get(pkey, "#3b82f6"),
                    })
                drawings.append({
                    "count": int(d.get("count") or 1),
                    "rects": rects,
                    "sheet_legend": sheet_legend,
                })
            sheet_items.append({
                "key": k,
                "name": it["name"],
                "grade": it["grade"],
                "selected_code": sel_code,
                "options": it.get("options") or [],
                "sheet_w": sw,
                "sheet_l": sl,
                "sheets": int(gd.get("sheets") or 0),
                "more": int(gd.get("more") or 0),
                "waste_pct": it.get("waste_pct", 0.0),
                "buy_main": it.get("buy_main", ""),
                "buy_weight_kg": it.get("buy_weight_kg", 0.0),
                "cost": it.get("cost", 0.0),
                "legend": legend,
                "drawings": drawings,
            })

        # ── 3. Гильотина · доборка (независимый выбор Стандарт/Бухта ПО КАЖДОМУ материалу) ──
        dobor_items = []
        if "dobor_order_ids" in self._fields:
            from html import escape as _esc
            try:
                from odoo.addons.pmk_calc.tools import dobor_cut as _DC
            except ImportError:
                _DC = None
            for do in self.dobor_order_ids.sorted("id"):
                if not do.line_ids:
                    continue
                groups = {}
                for idx_l, dline in enumerate(do.line_ids.sorted(lambda l: (l.sequence, l.id)), 1):
                    if not (dline.developed_width and dline.plank_length and dline.qty):
                        continue
                    sname = dline.sheet_id.display_name if dline.sheet_id else "Лист (доборка)"
                    coat = dline.coating_id.name if dline.coating_id else ""
                    gkey = (sname, coat)
                    if gkey not in groups:
                        mps = (
                            (dline.sheet_id.mass_per_sqm if dline.sheet_id else 0.0)
                            or (dline._mass_per_sqm(dline.thickness) if hasattr(dline, "_mass_per_sqm") else 3.53)
                        )
                        groups[gkey] = {
                            "sname": sname,
                            "coat": coat,
                            "mass": mps,
                            "strips": [],
                        }
                    groups[gkey]["strips"].append((dline.developed_width, dline.plank_length, "№%d" % idx_l, dline.qty))

                for (sname, coat), g in groups.items():
                    mkey = "sheet_dobor|%s|%s" % (sname, coat)
                    it = items_by_key.get(mkey) or {}
                    sel_code = it.get("selected_code") or "1250x2500"
                    src = "coil" if sel_code == "coil_1250" else "stock"
                    maps_html = ""
                    note = ""
                    opts_meta = []
                    if _DC:
                        try:
                            res = _DC.plan(g["strips"], g["mass"])
                            sv = res["saving"]
                            note = (
                                "С бухты экономия %.1f кг (%.1f%%) против стандарта." % (sv["kg"], sv["pct"])
                                if sv["kg"] > 0.05
                                else "С бухты экономии нет — стандартный лист."
                            )
                            for s_code, opt_code, opt_lbl in (
                                ("stock", "1250x2500", "Стандарт 1250×2500"),
                                ("coil", "coil_1250", "Бухта 1250"),
                            ):
                                v = res[s_code]
                                cnt = "%d л." % v["sheets"] + (" + %d заг." % v["ready"] if v.get("ready") else "")
                                opts_meta.append({
                                    "code": opt_code,
                                    "label": opt_lbl,
                                    "sub": "%s · %.1f кг · %g%%" % (cnt, v["kg"], round(v["util_pct"], 1)),
                                    "lengths": v["lengths"],
                                    "is_best": (s_code == "coil" and sv["kg"] > 0.05) or (s_code == "stock" and sv["kg"] <= 0.05),
                                })
                            chosen = res[src]

                            def _compact_dobor_svg(card):
                                L_mm = float(card["length"])
                                base_w = 380.0
                                sc = base_w / float(_DC.SHEET_L)
                                W_px = L_mm * sc
                                H_px = float(_DC.SHEET_W) * sc
                                vb_w, vb_h = W_px + 2.0, H_px + 4.0
                                p = [
                                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %.1f %.1f" width="%.1f" height="%.1f" class="pmk-cut-sheet">'
                                    % (vb_w, vb_h, vb_w, vb_h),
                                    '<defs><pattern id="dh" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
                                    '<line x1="0" y1="0" x2="0" y2="7" stroke="#c9c2b2" stroke-width="1.2"/></pattern></defs>',
                                    '<rect x="1" y="2" width="%.1f" height="%.1f" fill="#f3f1ec" stroke="#8a857a" stroke-width="1"/>'
                                    % (W_px, H_px),
                                ]
                                for bnd in card["bands"]:
                                    x0 = 1.0 + bnd["y"] * sc
                                    for item_d in bnd["items"]:
                                        rx, ry = x0, 2.0 + item_d["x"] * sc
                                        rw, rh = item_d["l"] * sc, item_d["w"] * sc
                                        p.append(
                                            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#dfe9c4" stroke="#5d6b2a" stroke-width="0.9"/>'
                                            % (rx, ry, rw, rh)
                                        )
                                        if bnd["L"] - item_d["l"] > 0.5:
                                            p.append(
                                                '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="url(#dh)"/>'
                                                % (rx + rw, ry, (bnd["L"] - item_d["l"]) * sc, rh)
                                            )
                                        txt = "%s · %s" % (item_d["label"], item_d["dims"])
                                        fs = min(13.5, max(8.5, rh * 0.54))
                                        need_w = len(txt) * fs * 0.58 + 8.0
                                        if rw < need_w and rh > rw:
                                            fv = min(12.0, max(8.0, rw * 0.58))
                                            if fv >= 7.5:
                                                p.append(
                                                    '<text transform="translate(%.1f %.1f) rotate(90)" font-size="%.1f" font-weight="600" fill="#1f2937">%s</text>'
                                                    % (rx + (rw - fv) / 2.0 + 1.5, ry + 5.0, fv, _esc(txt))
                                                )
                                        elif rh >= 10.5:
                                            if rw < need_w:
                                                fs = max(8.0, fs * (rw - 6.0) / max(need_w, 1.0))
                                            p.append(
                                                '<text x="%.1f" y="%.1f" font-size="%.1f" font-weight="600" fill="#1f2937" dominant-baseline="central">%s</text>'
                                                % (rx + 6.0, ry + rh / 2.0, fs, _esc(txt))
                                            )
                                    if _DC.SHEET_W - bnd["used"] > 0.5:
                                        p.append(
                                            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="url(#dh)"/>'
                                            % (x0, 2.0 + bnd["used"] * sc, bnd["L"] * sc, (_DC.SHEET_W - bnd["used"]) * sc)
                                        )
                                tail_mm = L_mm - sum(bnd["L"] for bnd in card["bands"])
                                if tail_mm > 0.5:
                                    p.append(
                                        '<rect x="%.1f" y="2" width="%.1f" height="%.1f" fill="url(#dh)"/>'
                                        % (1.0 + (L_mm - tail_mm) * sc, tail_mm * sc, H_px)
                                    )
                                p.append("</svg>")
                                return "".join(p)

                            maps_html = "".join(
                                '<div class="pmk-cut-map" style="flex-basis:%dpx"><div class="pmk-cut-map__title">%s</div>%s</div>' % (
                                    max(150, int(380 * m["length"] / _DC.SHEET_L)) + 6,
                                    _esc(_DC.card_title(m)),
                                    _compact_dobor_svg(m),
                                )
                                for m in chosen["maps"]
                            )
                        except Exception as err:  # noqa: BLE001
                            note = str(err)
                    dobor_items.append({
                        "key": mkey,
                        "order_id": do.id,
                        "order_name": do.name or ("Доборка #%d" % do.id),
                        "name": sname,
                        "grade": coat,
                        "selected_code": sel_code,
                        "buy_main": it.get("buy_main", ""),
                        "waste_pct": it.get("waste_pct", 0.0),
                        "cost": it.get("cost", 0.0),
                        "note": note,
                        "options": opts_meta,
                        "maps_html": maps_html,
                    })

        # ── 4. Лазер · вентзонты (pmk_vent_nest + матрица свеса) ──
        # На odoo_stage (где --max-cron-threads=0) подталкиваем сбор результатов при открытии/обновлении
        if "vent_order_ids" in self._fields and self.vent_order_ids:
            Job = self.env.get("pmk.vent.nest.job")
            if Job is not None and hasattr(Job, "_cron_collect"):
                active_jobs = Job.sudo().search([
                    ("order_id", "in", self.vent_order_ids.ids),
                    ("state", "in", ("queued", "running")),
                ])
                if active_jobs:
                    try:
                        Job.sudo()._cron_collect()
                    except Exception:  # noqa: BLE001
                        _logger.exception("pmk_orders: _cron_collect failed during pmk_cutting_tab")

        vent_orders = []
        import re as _re_vl

        def _fmt_vent_lengths(raw):
            """2500 × 6 -> 2500 мм × 6 шт; 2800 × 2 + 2650 -> 2800 мм × 2 шт + 2650 мм."""
            if not raw:
                return ""
            parts = []
            for seg in str(raw).split("+"):
                seg = seg.strip()
                if not seg:
                    continue
                m = _re_vl.match(r"^(\d+(?:[.,]\d+)?)\s*[×xх*]\s*(\d+)$", seg)
                if m:
                    parts.append("%s мм × %s шт" % (m.group(1), m.group(2)))
                elif _re_vl.match(r"^\d+(?:[.,]\d+)?$", seg):
                    parts.append("%s мм" % seg)
                else:
                    parts.append(seg)
            return " + ".join(parts)

        if "vent_order_ids" in self._fields:
            for vo in self.vent_order_ids.sorted("id"):
                if not vo.line_ids:
                    continue
                mats = []
                if "nest_material_ids" in vo._fields:
                    for nm in vo.nest_material_ids.sorted(lambda m: (m.sequence, m.id)):
                        raw_rows = nm._rows()
                        best_row = nm._best()
                        best_sves = int(float(best_row["sves"])) if best_row else None
                        best_src = best_row.get("source") if best_row else None
                        price_kg = float(nm.price_kg or 0.0)
                        sves_levels = sorted(
                            {int(float(r["sves"])) for r in raw_rows if r.get("sves")},
                            reverse=True,
                        ) or [150, 145, 140, 135, 130, 125]
                        matrix = []
                        for sv in sves_levels:
                            cells = {}
                            for src in ("stock", "coil"):
                                rr = nm._row(sv, src)
                                kg = round(float(rr.get("kg") or 0.0), 1)
                                err = rr.get("error") or ""
                                cells[src] = {
                                    "kg": kg,
                                    "lengths": _fmt_vent_lengths(rr.get("lengths") or ""),
                                    "sheets": int(rr.get("sheets") or 0),
                                    "cost": round(kg * price_kg, 0) if (kg and price_kg) else 0.0,
                                    "error": err,
                                    "is_best": (sv == best_sves and src == best_src),
                                    "is_selected": (int(nm.sves or 150) == sv and nm.choice == src),
                                }
                            matrix.append({"sves": sv, "stock": cells["stock"], "coil": cells["coil"]})
                        mats.append({
                            "id": nm.id,
                            "color": nm.color,
                            "thickness": nm.thickness,
                            "choice": nm.choice,
                            "sves": int(nm.sves or 150),
                            "recommend": nm.recommend,
                            "choice_kg": round(float(nm.choice_kg or 0.0), 1),
                            "choice_lengths": _fmt_vent_lengths(nm.choice_lengths or ""),
                            "price_kg": round(price_kg, 1),
                            "matrix": matrix,
                        })
                quick_vent_items = [it for it in (metal.get("items") or []) if it.get("station") == "vent_laser"]
                has_png = bool(getattr(vo, "nest_png", False))
                vent_orders.append({
                    "id": vo.id,
                    "name": vo.name or ("ВЗ #%d" % vo.id),
                    "line_count": len(vo.line_ids),
                    "nest_status": getattr(vo, "nest_status", "") or "Раскрой ещё не считали.",
                    "nest_status_kind": getattr(vo, "nest_status_kind", "none") or "none",
                    "nest_busy": bool(getattr(vo, "nest_busy", False)),
                    "has_png": has_png,
                    "png_url": ("/web/image/pmk.vent.hood.order/%d/nest_png" % vo.id) if has_png else "",
                    "materials": mats,
                    "quick_items": quick_vent_items,
                })

        return {
            "spec_id": self.id,
            "spec_name": self.name or "",
            "linear_items": linear_items,
            "sheet_items": sheet_items,
            "dobor_items": dobor_items,
            "vent_orders": vent_orders,
        }

    def pmk_set_dobor_cut_source(self, order_id, source):
        """Переключить Стандарт/Бухта для заказа доборки прямо со вкладки «Раскрой»
        и синхронизировать выбор с вкладкой «Металл»."""
        self.ensure_one()
        self.check_access("write")
        if source not in ("stock", "coil"):
            raise UserError(_("Неизвестный вариант раскроя доборки."))
        do = self.env["pmk.dobor.order"].browse(int(order_id)).exists()
        if not do or do not in self.dobor_order_ids:
            raise UserError(_("Заказ доборки не относится к этому расчёту."))
        do.cut_source = source
        # Синхронизируем выбор в pmk_buy_choices_json для всех доборочных строк этого заказа
        try:
            choices = json.loads(self.pmk_buy_choices_json or "{}")
            if not isinstance(choices, dict):
                choices = {}
        except (TypeError, ValueError):
            choices = {}
        opt_code = "coil_1250" if source == "coil" else "1250x2500"
        for dline in do.line_ids:
            sname = dline.sheet_id.display_name if dline.sheet_id else "Лист (доборка)"
            coat = dline.coating_id.name if dline.coating_id else ""
            choices["sheet_dobor|%s|%s" % (sname, coat)] = opt_code
        self.with_context(**{SPEC_WRITING: True}).write({
            "pmk_buy_choices_json": json.dumps(choices, ensure_ascii=False),
        })
        return self.pmk_cutting_tab()

    def pmk_set_vent_nest_choice(self, mat_id, sves, source):
        """Зафиксировать выбор ячейки «свес × склад/бухта» в pmk.vent.nest.material
        и синхронизировать с вкладкой «Металл»."""
        self.ensure_one()
        self.check_access("write")
        nm = self.env["pmk.vent.nest.material"].browse(int(mat_id)).exists()
        if not nm or nm.order_id not in self.vent_order_ids:
            raise UserError(_("Материал раскроя не относится к этому расчёту."))
        if source not in ("stock", "coil"):
            raise UserError(_("Неизвестный вариант раскроя."))
        nm.write({"sves": str(int(sves)), "choice": source})
        # Сбрасываем ручной override в pmk_buy_choices_json, чтобы «Металл» брал выбор из pmk_vent_nest
        try:
            choices = json.loads(self.pmk_buy_choices_json or "{}")
            if not isinstance(choices, dict):
                choices = {}
        except (TypeError, ValueError):
            choices = {}
        for k in list(choices.keys()):
            if k.startswith("sheet_vent|"):
                choices.pop(k, None)
        self.with_context(**{SPEC_WRITING: True}).write({
            "pmk_buy_choices_json": json.dumps(choices, ensure_ascii=False),
        })
        return self.pmk_cutting_tab()

    def pmk_start_vent_nest(self, order_id):
        """Запустить фоновый раскрой и перебор свеса (pmk_vent_nest) прямо со вкладки «Раскрой»."""
        self.ensure_one()
        self.check_access("write")
        vo = self.env["pmk.vent.hood.order"].browse(int(order_id)).exists()
        if not vo or vo not in self.vent_order_ids:
            raise UserError(_("Заказ вентзонтов не относится к этому расчёту."))
        vo.action_nest_plan()
        return self.pmk_cutting_tab()

    # ─── Черновик идёт за расчётом ──────────────────────────────────────
    def write(self, vals):
        if self.env.context.get(SPEC_WRITING) or not (SPEC_FIELDS & set(vals)):
            return super().write(vals)
        res = super(MetalSpecInvoice, self.with_context(**{SPEC_WRITING: True})).write(vals)
        self._pmk_sync_draft_invoices()
        return res

    def _pmk_sync_draft_invoices(self):
        """Черновики счетов с этими расчётами — вслед за расчётом (без
        редакций). Отправленные, в работе, отменённые и снимки не трогаем."""
        specs = self.exists()
        if not specs:
            return
        orders = self.env["sale.order"].sudo().search([
            ("pmk_spec_id", "in", specs.ids), ("state", "=", "draft"),
            ("pmk_is_revision", "=", False)])
        for order in orders:
            try:
                with self.env.cr.savepoint():
                    order._pmk_sync_from_spec()
            except Exception as error:  # noqa: BLE001 — сохранение расчёта важнее
                _logger.exception("pmk_orders: черновик %s не обновился из расчёта", order.id)
                order._pmk_note(_(
                    "Черновик не обновился из расчёта %(spec)s (%(error)s): нажмите «Счёт» в "
                    "расчёте ещё раз или скажите администратору.",
                    spec=order.pmk_spec_id.name, error=str(error)))


class MetalSpecProductInvoice(models.Model):
    _inherit = "pmk.metal.spec.product"

    @api.model_create_multi
    def create(self, vals_list):
        products = super().create(vals_list)
        if not self.env.context.get(SPEC_WRITING):
            products.spec_id._pmk_sync_draft_invoices()
        return products

    def write(self, vals):
        if self.env.context.get(SPEC_WRITING) or not (PRODUCT_FIELDS & set(vals)):
            return super().write(vals)
        specs = self.spec_id
        res = super().write(vals)
        (specs | self.spec_id)._pmk_sync_draft_invoices()
        return res

    def unlink(self):
        specs = self.spec_id
        res = super().unlink()
        if not self.env.context.get(SPEC_WRITING):
            specs._pmk_sync_draft_invoices()
        return res

