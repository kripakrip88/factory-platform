# -*- coding: utf-8 -*-
"""Строка счёта покупателю ↔ изделие расчёта (шаги З-2 и З-9).

Строка счёта — одно изделие расчёта: состав, вес и металл живут в расчёте,
строка помнит, из какого изделия она пришла. По этой связи редакция знает,
какие строки заменить заново из расчёта, а какие (услуги: доставка, монтаж)
оставить. Строки прежней редакции (снимка) только для чтения.

ШАГ З-9 (решение Антона 08.10.2026): «две правды» — правка цены или
количества прямо в счёте расходится с расчётом. Строки-изделия в счёте только
для чтения: в форме (readonly по pmk_from_spec) и на сервере — запись ДРУГОГО
значения названия, количества, цены, товара, единицы, скидки и удаление
такой строки — ошибкой с подсказкой «Изменить в расчёте». Свои операции
(пересборка черновика из расчёта, редакция, снимок) идут через sudo с флагом
контекста (sale_order.spec_lines_allowed) — флаг без sudo не действует.
Порядок строк (sequence) и налог правятся свободно: налог ставит режим
организации, порядок ничего не меняет в сумме.

«ДОБАВИТЬ УСЛУГУ». Кнопка под строками ставит контекст pmk_add_service —
новая строка сразу с товаром «Услуга» (data/product.xml): описание, количество
и цену пишут в счёте, налог — режим организации (pmk_org). Строка без товара
и без типа (раздел, заметка) у нашего счёта тоже получает «Услугу» —
страховка, если кнопку подменят.
"""
from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .product_template import PMK_PROD_TYPES
from .sale_order import ADD_SERVICE, freeze_allowed, snapshot_error, spec_lines_allowed

# Поля строки-изделия, которые меняют в расчёте, а не в счёте.
# Цену клиенту (price_unit / ₽/т) и количество (product_uom_qty) разрешено
# править прямо во вкладке «Изделия» с автоматической синхронизацией в расчёт.
SPEC_LOCKED_FIELDS = ("name", "product_id",
                      "product_uom_id", "discount", "pmk_spec_product_id", "pmk_from_spec",
                      "pmk_dobor_line_id", "pmk_vent_line_id")


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    pmk_spec_product_id = fields.Many2one(
        "pmk.metal.spec.product", "Изделие расчёта", index=True,
        ondelete="set null", copy=False,
        help="Изделие расчёта, из которого пришла строка. Состав и вес — в расчёте.")
    # Категории расчёта (12.10.2026): позиция доборки и размер вентзонтов с ручной ценой.
    pmk_dobor_line_id = fields.Many2one(
        "pmk.dobor.order.line", "Позиция доборки", index=True, ondelete="set null", copy=False)
    pmk_dobor_snapshot_json = fields.Text(
        "Эскиз доборки (JSON)", copy=False,
        help="Снимок профиля из построителя в таблице партии доборки — переносится в ДОБ-документ.")
    pmk_dobor_bends = fields.Integer("Гибы доборки", default=0, copy=False)
    pmk_dobor_group_id = fields.Many2one(
        "pmk.dobor.batch", "Партия доборки", index=True, ondelete="set null", copy=False)
    pmk_dobor_row_json = fields.Text("Параметры строки доборки (JSON)", copy=False)
    pmk_vent_line_id = fields.Many2one(
        "pmk.vent.hood", "Вентзонт", index=True, ondelete="set null", copy=False)
    # Отдельный признак, а не «есть изделие»: изделие удалили из расчёта —
    # ссылка обнулится (set null), а строка всё равно расчётная, и новая
    # редакция должна её заменить, а не оставить как ручную.
    pmk_from_spec = fields.Boolean(
        "Из расчёта", copy=False,
        help="Строка выставлена из расчёта: меняют её в расчёте, новая редакция заменит "
             "её заново. Услуги (доставка, монтаж) правятся в счёте, редакция их "
             "переносит.")
    pmk_has_picker = fields.Boolean(
        "Есть калькулятор подбора", compute="_compute_pmk_has_picker",
        help="Точка расширения: для типовых параметрических изделий (болты, закладные, "
             "опоры…) показывает иконку калькулятора прямо в строке счёта.")
    pmk_picker_state = fields.Selection(
        [
            ("empty", "Спецификация не заполнена"),
            ("partial", "Не хватает цен на металл"),
            ("ready", "Спецификация и цены заполнены"),
        ],
        "Статус калькулятора",
        compute="_compute_pmk_picker_state",
        help="🔴 Спецификация не заполнена; 🟡 есть спецификация/калькулятор, но нет цен на металл; "
             "🟢 есть спецификация и цены на весь металлопрокат.",
    )
    pmk_price_status = fields.Selection(
        [("green", "Полный расчёт"), ("yellow", "Не хватает цен"), ("red", "Без расчёта")],
        "Статус цены", compute="_compute_pmk_price_status",
    )
    pmk_price_dot = fields.Html(
        "Индикатор цены", compute="_compute_pmk_price_status", sanitize=False,
    )
    pmk_line_icon_key = fields.Char(
        "Тип изделия", compute="_compute_pmk_line_icon_key",
    )
    pmk_type_locked = fields.Boolean(
        "Категория закреплена за шаблоном", compute="_compute_pmk_line_icon_key",
    )
    pmk_prod_type = fields.Selection(
        PMK_PROD_TYPES,
        "Тип изделия (производство)",
        compute="_compute_pmk_tmpl_meta",
        inverse="_inverse_pmk_prod_type",
    )
    pmk_doc_ref = fields.Char(
        "№ РД / чертежа",
        compute="_compute_pmk_tmpl_meta",
        inverse="_inverse_pmk_doc_ref",
    )
    pmk_unit_weight_kg = fields.Float(
        "Вес 1, кг",
        compute="_compute_pmk_unit_weight_kg",
        digits=(12, 2),
        help="Вес одного изделия (из расчёта, калькулятора или карточки номенклатуры).",
    )
    pmk_price_per_ton = fields.Float(
        "₽/т",
        compute="_compute_pmk_price_per_ton",
        inverse="_inverse_pmk_price_per_ton",
        digits=(12, 0),
        help="Цена клиенту за тонну изделия — при вводе автоматически пересчитывает цену за 1 шт по весу.",
    )
    pmk_price_per_kg = fields.Float(
        "₽/кг",
        compute="_compute_pmk_price_per_kg",
        inverse="_inverse_pmk_price_per_kg",
        digits=(12, 0),
        help="Цена клиенту за килограмм изделия — при вводе автоматически пересчитывает цену за 1 шт по весу.",
    )
    pmk_mod_selected = fields.Boolean("Выбрать для модификации", default=False, copy=False)
    pmk_mod_base_price = fields.Float("Базовая цена (до модиф.)", digits="Product Price", copy=True)
    pmk_mod_base_name = fields.Char("Базовое название (до модиф.)", copy=True)
    pmk_mod_paint_unit = fields.Float("Покраска, ₽/шт", digits="Product Price", copy=True)
    pmk_mod_bend_unit = fields.Float("Гибка, ₽/шт", digits="Product Price", copy=True)
    pmk_mod_json = fields.Text("Разбивка модификаций (JSON)", copy=True)
    pmk_adj_base_price = fields.Float("Цена до скидки/наценки", digits="Product Price", copy=True)
    pmk_adj_pct = fields.Float(
        "±%", digits=(6, 1), default=0.0, copy=True,
        help="Скидка (−) или наценка (+) в процентах к цене позиции. Например: -5 (скидка 5%) или 10 (наценка 10%).",
    )

    @api.onchange("pmk_adj_pct")
    def _onchange_pmk_adj_pct(self):
        for line in self:
            if line.display_type or line.is_downpayment:
                continue
            pct = float(line.pmk_adj_pct or 0.0)
            base = line.pmk_adj_base_price if line.pmk_adj_base_price else (line.price_unit or 0.0)
            if not line.pmk_adj_base_price and base:
                line.pmk_adj_base_price = base
            if base:
                line.price_unit = float(round(base * (1.0 + pct / 100.0)))

    @api.depends(
        "display_type",
        "pmk_spec_product_id",
        "pmk_vent_line_id",
        "pmk_dobor_line_id",
        "pmk_dobor_row_json",
        "name",
        "product_id",
        "product_id.weight",
        "product_template_id",
        "product_template_id.weight",
    )
    def _compute_pmk_unit_weight_kg(self):
        for line in self:
            if line.display_type or line.is_downpayment:
                line.pmk_unit_weight_kg = 0.0
                continue
            w = 0.0
            if line.pmk_spec_product_id:
                p = line.pmk_spec_product_id.sudo()
                w = float(getattr(p, "weight_one", 0.0) or 0.0)
                if not w and getattr(p, "weight_total", 0.0):
                    w = float(p.weight_total) / (float(p.qty or 1.0))
            elif line.pmk_vent_line_id:
                h = line.pmk_vent_line_id.sudo()
                qty = float(getattr(h, "qty", 1.0) or 1.0)
                w = float(getattr(h, "total_mass_net_kg", 0.0) or 0.0) / qty
            elif line.pmk_dobor_line_id:
                d = line.pmk_dobor_line_id.sudo()
                qty = float(getattr(d, "qty", 1.0) or 1.0)
                w = float(getattr(d, "weight_total", 0.0) or 0.0) / qty
            if not w and (line.pmk_dobor_row_json or line.pmk_prod_type == "dobor"):
                try:
                    import json as _json
                    from .dobor_invoice_wizard import _parse_dev_expr, _parse_dobor_text, STANDARD_DOBOR_THICKNESS, STANDARD_PLANK_LEN
                    from odoo.addons.pmk_calc.models.dobor import STEEL_DENSITY_FACTOR
                    meta = _json.loads(line.pmk_dobor_row_json) if line.pmk_dobor_row_json else {}
                    dev_expr = (meta.get("dev_expr") or "").strip()
                    length_mm = float(meta.get("length") or 0)
                    sheet_id = int(meta.get("sheet_id") or 0)
                    if not dev_expr and line.name:
                        parsed, err = _parse_dobor_text(line.env, line.name)
                        if not err and parsed:
                            dev_expr = (parsed.get("dev_expr") or "").strip()
                            length_mm = length_mm or float(parsed.get("plank_length") or 0)
                            sheet_id = sheet_id or int(parsed.get("sheet_id") or 0)
                    if dev_expr:
                        dev_mm, _b, _n = _parse_dev_expr(dev_expr)
                        length_mm = length_mm or float(STANDARD_PLANK_LEN)
                        mass_sqm = 0.0
                        if sheet_id:
                            sh = line.env["pmk.metal.sheet"].sudo().browse(sheet_id).exists()
                            if sh:
                                mass_sqm = float(getattr(sh, "mass_per_sqm", 0.0) or (float(sh.thickness_mm or 0.0) * STEEL_DENSITY_FACTOR))
                        if not mass_sqm:
                            mass_sqm = float(STANDARD_DOBOR_THICKNESS) * STEEL_DENSITY_FACTOR
                        if dev_mm > 0 and length_mm > 0:
                            w = (dev_mm / 1000.0) * (length_mm / 1000.0) * mass_sqm
                except Exception:
                    pass
            if not w:
                w = float(line.product_id.weight or line.product_template_id.weight or 0.0)
            line.pmk_unit_weight_kg = round(w, 2) if w > 0 else 0.0

    @api.depends("price_unit", "pmk_unit_weight_kg")
    def _compute_pmk_price_per_ton(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.price_unit > 0:
                line.pmk_price_per_ton = round(line.price_unit * 1000.0 / line.pmk_unit_weight_kg)
            else:
                line.pmk_price_per_ton = 0.0

    def _inverse_pmk_price_per_ton(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.pmk_price_per_ton > 0:
                new_price = float(round(line.pmk_price_per_ton * line.pmk_unit_weight_kg / 1000.0))
                if abs((line.price_unit or 0.0) - new_price) > 0.005:
                    line.price_unit = new_price

    @api.onchange("pmk_price_per_ton")
    def _onchange_pmk_price_per_ton(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.pmk_price_per_ton > 0:
                line.price_unit = float(round(line.pmk_price_per_ton * line.pmk_unit_weight_kg / 1000.0))

    @api.depends("price_unit", "pmk_unit_weight_kg")
    def _compute_pmk_price_per_kg(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.price_unit > 0:
                line.pmk_price_per_kg = float(round(line.price_unit / line.pmk_unit_weight_kg))
            else:
                line.pmk_price_per_kg = 0.0

    def _inverse_pmk_price_per_kg(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.pmk_price_per_kg > 0:
                new_price = float(round(line.pmk_price_per_kg * line.pmk_unit_weight_kg))
                if abs((line.price_unit or 0.0) - new_price) > 0.005:
                    line.price_unit = new_price

    @api.onchange("pmk_price_per_kg")
    def _onchange_pmk_price_per_kg(self):
        for line in self:
            if line.pmk_unit_weight_kg > 0 and line.pmk_price_per_kg > 0:
                line.price_unit = float(round(line.pmk_price_per_kg * line.pmk_unit_weight_kg))

    @api.depends(
        "product_template_id", "product_template_id.pmk_prod_type", "product_template_id.pmk_doc_ref",
        "product_id", "product_id.product_tmpl_id.pmk_prod_type", "product_id.product_tmpl_id.pmk_doc_ref",
    )
    def _compute_pmk_tmpl_meta(self):
        for line in self:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            line.pmk_prod_type = tmpl.pmk_prod_type if tmpl else False
            line.pmk_doc_ref = tmpl.pmk_doc_ref if tmpl else False

    def _inverse_pmk_prod_type(self):
        for line in self:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if tmpl and tmpl.id and tmpl.pmk_prod_type != line.pmk_prod_type:
                tmpl.sudo().write({"pmk_prod_type": line.pmk_prod_type or False})

    def _inverse_pmk_doc_ref(self):
        for line in self:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if tmpl and tmpl.id and (tmpl.pmk_doc_ref or "") != (line.pmk_doc_ref or ""):
                tmpl.sudo().write({"pmk_doc_ref": (line.pmk_doc_ref or "").strip() or False})

    @api.model
    def _pmk_system_typical_tmpl_ids(self):
        xids = (
            "pmk_orders.product_vent_typical",
            "pmk_orders.product_dobor_typical",
            "pmk_orders.product_plate_typical",
            "pmk_orders.product_fence_typical",
            "pmk_orders.product_ebk_typical",
            "pmk_orders.product_gutter_typical",
            "pmk_orders.product_extra_service",
            "pmk_orders.product_mk_service",
            "pmk_bolt.product_bolt_typical",
            "pmk_zakladnye.product_zk_typical",
            "pmk_kolodec.product_kolodec_typical",
        )
        ids = set()
        for xid in xids:
            rec = self.env.ref(xid, raise_if_not_found=False)
            if rec:
                ids.add(rec.id)
        return ids

    @api.model
    def pmk_set_product_meta(
        self, line_id=False, tmpl_id=False, prod_id=False,
        prod_type=None, doc_ref=None, type_id=False,
    ):
        """Безопасно обновить категорию изделия (pmk_type_id / pmk_prod_type) и № РД (pmk_doc_ref)
        в карточке номенклатуры прямо из строки счёта без запуска onchange/валидации счёта.
        Системные типовые шаблоны калькуляторов менять нельзя."""
        line = self.browse(int(line_id)).exists() if line_id else self.env["sale.order.line"]
        tmpl = self.env["product.template"].browse(int(tmpl_id)).exists() if tmpl_id else self.env["product.template"]
        if not tmpl and prod_id:
            prod = self.env["product.product"].browse(int(prod_id)).exists()
            tmpl = prod.product_tmpl_id if prod else tmpl
        if not tmpl and line:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
        if not tmpl:
            return {"ok": False}
        if tmpl.id in self._pmk_system_typical_tmpl_ids():
            return {"ok": False, "locked": True}
        is_ms_stub = bool(
            "моегосклада" in (tmpl.name or "").lower()
            or "мойсклад" in (tmpl.name or "").lower()
            or (tmpl.default_code or "").upper() in ("MS-ITEM", "MS-GENERIC", "MOYSKLAD")
        )
        vals = {}
        icon_key = None
        if type_id:
            ptype_rec = self.env["pmk.product.type"].browse(int(type_id)).exists()
            if ptype_rec:
                vals["pmk_type_id"] = ptype_rec.id
                valid_sel = {k for k, _lbl in PMK_PROD_TYPES}
                if ptype_rec.code in valid_sel:
                    vals["pmk_prod_type"] = ptype_rec.code
                elif ptype_rec.icon_key in valid_sel:
                    vals["pmk_prod_type"] = ptype_rec.icon_key
                else:
                    vals["pmk_prod_type"] = "other"
                is_custom = bool(tmpl.pmk_customer_id) if not is_ms_stub else False
                target_cat = ptype_rec.categ_custom_id if is_custom else (ptype_rec.categ_typical_id or ptype_rec.categ_custom_id)
                if target_cat:
                    vals["categ_id"] = target_cat.id
                icon_key = ptype_rec.icon_key or "metal"
        elif prod_type is not None:
            vals["pmk_prod_type"] = prod_type or False
        if doc_ref is not None:
            vals["pmk_doc_ref"] = (doc_ref or "").strip() or False
        if vals:
            if is_ms_stub and line:
                # Не мутируем общую заглушку «Позиция из МоегоСклада» (иначе поменяется во всех счетах МС!):
                # создаём отдельную карточку под эту строку и перепривязываем строку с сохранением цены/кол-ва.
                new_vals = dict(vals)
                new_vals.setdefault("name", (line.name or "Позиция").strip()[:160])
                new_vals.setdefault("type", "consu")
                new_vals.setdefault("sale_ok", True)
                new_vals.setdefault("purchase_ok", True)
                if line.product_uom_id:
                    new_vals["uom_id"] = line.product_uom_id.id
                new_tmpl = self.env["product.template"].sudo().create(new_vals)
                saved_name, saved_qty, saved_price = line.name, line.product_uom_qty, line.price_unit
                line.sudo().with_context(pmk_orders_skip_spec_sync=True).write({
                    "product_id": new_tmpl.product_variant_id.id,
                    "name": saved_name,
                    "product_uom_qty": saved_qty,
                    "price_unit": saved_price,
                })
                tmpl = new_tmpl
            elif not is_ms_stub:
                tmpl.sudo().write(vals)
        return {
            "ok": True,
            "tmpl_id": tmpl.id,
            "prod_type": tmpl.pmk_prod_type or "",
            "icon_key": icon_key or (tmpl.pmk_type_id.icon_key if tmpl.pmk_type_id else (tmpl.pmk_prod_type or "metal")),
            "doc_ref": tmpl.pmk_doc_ref or "",
        }

    @api.depends(
        "display_type", "product_id", "product_template_id",
        "product_template_id.pmk_prod_type", "pmk_prod_type", "name",
    )
    def _compute_pmk_line_icon_key(self):
        ref = lambda xid: self.env.ref(xid, raise_if_not_found=False)
        by_tmpl = {}
        for xid, key in (
            ("pmk_orders.product_vent_typical", "vent"),
            ("pmk_orders.product_dobor_typical", "dobor"),
            ("pmk_orders.product_plate_typical", "plate"),
            ("pmk_orders.product_fence_typical", "fence3d"),
            ("pmk_orders.product_ebk_typical", "ebk"),
            ("pmk_orders.product_gutter_typical", "gutter"),
            ("pmk_bolt.product_bolt_typical", "bolt"),
            ("pmk_zakladnye.product_zk_typical", "zk"),
            ("pmk_kolodec.product_kolodec_typical", "kolodec"),
            ("pmk_orders.product_extra_service", "service"),
        ):
            rec = ref(xid)
            if rec:
                by_tmpl[rec.id] = key
        service_cat = ref("pmk_orders.product_categ_services")
        valid_icons = {
            "vent", "dobor", "plate", "fence3d", "ebk", "gutter", "bolt", "zk",
            "kolodec", "pile", "rebar", "truss", "ladder", "gate", "bracket", "pipe",
            "service", "metal",
        }

        locked_tmpls = self._pmk_system_typical_tmpl_ids()
        for line in self:
            if line.display_type or line.is_downpayment:
                line.pmk_line_icon_key = False
                line.pmk_type_locked = True
                continue
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            line.pmk_type_locked = bool(
                (tmpl and tmpl.id in locked_tmpls)
                or line.pmk_vent_line_id
                or line.pmk_dobor_line_id
            )
            if tmpl and tmpl.pmk_type_id and tmpl.pmk_type_id.icon_key in valid_icons:
                line.pmk_line_icon_key = tmpl.pmk_type_id.icon_key
                continue
            ptype = line.pmk_prod_type or (tmpl.pmk_prod_type if tmpl else False)
            if ptype and ptype in valid_icons:
                line.pmk_line_icon_key = ptype
                continue
            key = by_tmpl.get(tmpl.id) if tmpl else None
            if not key and tmpl and service_cat and tmpl.categ_id == service_cat:
                key = "service"
            line.pmk_line_icon_key = key or "metal"

    @api.depends(
        "display_type", "price_unit", "product_id", "product_template_id",
        "pmk_from_spec", "pmk_spec_product_id", "pmk_spec_product_id.price_customer_unit",
        "pmk_spec_product_id.line_ids",
        "pmk_dobor_line_id", "pmk_dobor_line_id.price_unit", "pmk_dobor_line_id.developed_width",
        "pmk_vent_line_id", "pmk_vent_line_id.price_unit", "pmk_vent_line_id.spec_json",
    )
    def _compute_pmk_price_status(self):
        service_tmpl = self.env.ref("pmk_orders.product_extra_service", raise_if_not_found=False)
        service_cat = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        for line in self:
            if line.display_type or line.is_downpayment:
                line.pmk_price_status = False
                line.pmk_price_dot = False
                continue
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if not line.pmk_from_spec and tmpl and (
                (service_tmpl and tmpl == service_tmpl)
                or (service_cat and tmpl.categ_id == service_cat)
            ):
                line.pmk_price_status = False
                line.pmk_price_dot = False
                continue

            status = "red"
            tip = _("Цена без расчёта (вписана вручную)")

            if line.pmk_spec_product_id:
                p = line.pmk_spec_product_id
                has_details = bool(p.line_ids)
                no_price = (p["no_price_count"] if "no_price_count" in p._fields else 0) or 0
                price = p.price_customer_unit or 0.0
                if has_details and not no_price and price > 0:
                    status = "green"
                    tip = _("Есть полный расчёт по спецификации")
                elif not has_details and price > 0:
                    status = "red"
                    tip = _("Цена указана без спецификации деталей")
                elif no_price:
                    status = "yellow"
                    tip = _("Не хватает цен в спецификации (без цены: %d поз.)") % no_price
                else:
                    status = "yellow"
                    tip = _("Расчёт не окончен — нет конечной цены")
            elif line.pmk_dobor_line_id:
                d = line.pmk_dobor_line_id
                if (d.developed_width or 0.0) > 0 and (d.price_unit or 0.0) > 0:
                    status = "green"
                    tip = _("Есть полный расчёт доборки")
                else:
                    status = "yellow"
                    tip = _("Не хватает профиля или цены в расчёте доборки")
            elif line.pmk_vent_line_id:
                v = line.pmk_vent_line_id
                if v.spec_json and (v.price_unit or 0.0) > 0:
                    status = "green"
                    tip = _("Есть полный расчёт вентзонта")
                else:
                    status = "yellow"
                    tip = _("Не хватает размеров или цены в расчёте вентзонта")

            line.pmk_price_status = status
            line.pmk_price_dot = Markup(
                '<span class="pmk-pdot pmk-pdot--%s" title="%s"></span>'
            ) % (status, escape(tip))

    @api.onchange("product_template_id")
    def _onchange_pmk_product_template_id(self):
        """Резолвим product_id на сервере за один onchange-запрос без лишнего
        сетевого круга get_single_product_variant (в ПМК нет вариаций-атрибутов)."""
        for line in self:
            tmpl = line.product_template_id
            if (
                tmpl
                and not tmpl.has_configurable_attributes
                and tmpl.type != "combo"
                and tmpl.product_variant_count == 1
            ):
                variant = tmpl.product_variant_id
                if variant and line.product_id != variant:
                    line.product_id = variant

    def _compute_pmk_has_picker(self):
        srv_categ = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        for line in self:
            if line.display_type or line.is_downpayment:
                line.pmk_has_picker = False
                continue
            if line.pmk_from_spec and line.order_id.pmk_spec_id:
                line.pmk_has_picker = True
                continue
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            is_service = bool(
                tmpl and (
                    (srv_categ and tmpl.categ_id == srv_categ)
                    or tmpl.pmk_prod_type == "service"
                )
            )
            line.pmk_has_picker = bool(tmpl and not is_service)

    @api.depends(
        "product_id", "product_template_id", "pmk_from_spec", "price_unit",
        "pmk_spec_product_id", "pmk_spec_product_id.line_ids",
        "pmk_dobor_line_id", "pmk_dobor_line_id.developed_width", "pmk_dobor_line_id.price_unit",
        "pmk_vent_line_id", "pmk_vent_line_id.spec_json", "pmk_vent_line_id.price_unit",
    )
    def _compute_pmk_picker_state(self):
        calc_xids = (
            "pmk_orders.product_vent_typical",
            "pmk_orders.product_dobor_typical",
            "pmk_orders.product_plate_typical",
            "pmk_orders.product_fence_typical",
            "pmk_orders.product_ebk_typical",
            "pmk_orders.product_gutter_typical",
            "pmk_bolt.product_bolt_typical",
            "pmk_zakladnye.product_zk_typical",
            "pmk_kolodec.product_kolodec_typical",
        )
        calc_ids = {
            rec.id
            for xid in calc_xids
            if (rec := self.env.ref(xid, raise_if_not_found=False))
        }
        for line in self:
            if line.pmk_spec_product_id:
                p = line.pmk_spec_product_id
                has_details = bool(p.line_ids)
                no_price = (p["no_price_count"] if "no_price_count" in p._fields else 0) or 0
                if not has_details:
                    line.pmk_picker_state = "empty"
                elif no_price:
                    line.pmk_picker_state = "partial"
                else:
                    line.pmk_picker_state = "ready"
            elif line.pmk_dobor_line_id:
                d = line.pmk_dobor_line_id
                if (d.developed_width or 0.0) > 0 and (d.price_unit or 0.0) > 0:
                    line.pmk_picker_state = "ready"
                elif (d.developed_width or 0.0) > 0:
                    line.pmk_picker_state = "partial"
                else:
                    line.pmk_picker_state = "empty"
            elif line.pmk_vent_line_id:
                v = line.pmk_vent_line_id
                if v.spec_json and (v.price_unit or 0.0) > 0:
                    line.pmk_picker_state = "ready"
                elif v.spec_json:
                    line.pmk_picker_state = "partial"
                else:
                    line.pmk_picker_state = "empty"
            else:
                tmpl = line.product_template_id or line.product_id.product_tmpl_id
                if tmpl and tmpl.id in calc_ids:
                    line.pmk_picker_state = "ready" if (line.price_unit or 0.0) > 0 else "partial"
                else:
                    line.pmk_picker_state = "empty"

    def _pmk_open_spec_product_modal(self, product):
        """Открыть Excel-калькулятор Бутика для конкретной позиции прямо поверх счёта."""
        return {
            "type": "ir.actions.client",
            "tag": "pmk_open_butik_product_modal",
            "params": {
                "spec_id": product.spec_id.id,
                "product_id": product.id,
                "title": product.name or _("Расчёт позиции"),
            },
        }

    def action_pmk_open_line_picker(self):
        """Открыть калькулятор подбора/пересчёта для текущей строки счёта.
        Для позиции из расчёта (или ручного изделия) открывает модальное окно
        калькулятора позиции (Прокат / Лист / Метизы / Покрытие + Цена) прямо
        поверх счёта — как в калькуляторе Бутика."""
        self.ensure_one()
        if self.pmk_spec_product_id:
            return self._pmk_open_spec_product_modal(self.pmk_spec_product_id)
        if self.pmk_from_spec and self.order_id.pmk_spec_id:
            return self.order_id.action_open_spec()
        order = self.order_id
        if order.state == "cancel" or order.pmk_is_revision:
            return False
        # Профильные калькуляторы по категории строки (водосточка, 3D-заборы, доборка, зонты, ЭБК, пластины, болты, МН, колодцы)
        profile_calcs = {
            "gutter":  ("pmk.gutter.invoice.wizard",  _("Водосточная система")),
            "fence3d": ("pmk.fence.invoice.wizard",   _("Заборы 3D")),
            "dobor":   ("pmk.dobor.invoice.wizard",   _("Доборные элементы")),
            "vent":    ("pmk.vent.invoice.wizard",    _("Вентиляционные зонты")),
            "ebk":     ("pmk.ebk.invoice.wizard",     _("Безопасность кровли")),
            "plate":   ("pmk.plate.invoice.wizard",   _("Пластины (лазер)")),
            "bolt":    ("pmk.bolt.invoice.wizard",    _("Фундаментные болты")),
            "zk":      ("pmk.zk.invoice.wizard",      _("Закладные детали МН")),
            "kolodec": ("pmk.kolodec.invoice.wizard", _("Колодцы (ТПР)")),
        }
        icon_key = self.pmk_line_icon_key
        if icon_key in profile_calcs:
            wiz_model, wiz_title = profile_calcs[icon_key]
            if wiz_model in self.env:
                return {
                    "type": "ir.actions.act_window",
                    "name": wiz_title,
                    "res_model": wiz_model,
                    "view_mode": "form",
                    "target": "new",
                    "context": {"default_order_id": order.id},
                }
        # Ручная строка-изделие (металлоконструкция): привязываем к расчёту и открываем модальный калькулятор позиции.
        spec = order._pmk_ensure_spec_record()
        if self.pmk_spec_product_id:
            return self._pmk_open_spec_product_modal(self.pmk_spec_product_id)
        prod = self.env["pmk.metal.spec.product"].with_context(
            pmk_orders_spec_writing=True
        ).create({
            "spec_id": spec.id,
            "name": self.name or _("Изделие"),
            "qty": max(1, int(round(self.product_uom_qty or 1))),
            "price_customer_unit": self.price_unit,
        })
        order._pmk_fill_spec_product_details(spec, self, prod)
        self.sudo().with_context(
            pmk_spec_lines_allowed=True,
            pmk_orders_skip_spec_sync=True,
        ).write({
            "pmk_from_spec": True,
            "pmk_spec_product_id": prod.id,
        })
        return self._pmk_open_spec_product_modal(prod)

    def _pmk_update_from_picker(self, vals, vent_vals=None, dobor_vals=None):
        """Обновить строку из окна подбора: если строка ручная — пишем в неё,
        если из расчёта (pmk_from_spec) — обновляем позицию в расчёте, а черновик
        счёта обновится сам (без «двух правд»)."""
        self.ensure_one()
        if not self.pmk_from_spec:
            self.write(vals)
            return
        if self.pmk_vent_line_id and vent_vals:
            self.pmk_vent_line_id.write(vent_vals)
            return
        if self.pmk_dobor_line_id and dobor_vals:
            if "pmk_dobor_bends" in vals:
                self.sudo().with_context(pmk_spec_lines_allowed=True, pmk_orders_skip_spec_sync=True).write({
                    "pmk_dobor_bends": vals["pmk_dobor_bends"],
                })
            self.pmk_dobor_line_id.write(dobor_vals)
            return
        if self.pmk_spec_product_id:
            prod_vals = {
                "name": vals.get("name") or self.name,
                "qty": max(1, int(round(vals.get("product_uom_qty") or self.product_uom_qty or 1))),
                "price_customer_unit": vals.get("price_unit", self.price_unit),
            }
            self.pmk_spec_product_id.write(prod_vals)
            return
        self.sudo().with_context(pmk_spec_lines_allowed=True).write(vals)

    def _pmk_check_not_snapshot(self, orders=None):
        if freeze_allowed(self.env):
            return
        for order in (orders if orders is not None else self.order_id):
            if order.pmk_is_revision:
                raise snapshot_error(order)

    def _pmk_spec_line_error(self):
        self.ensure_one()
        return UserError(_(
            "«%(name)s» пришло из расчёта %(spec)s: название, количество и цену изделия "
            "меняют в расчёте — кнопка «Изменить в расчёте». В счёте правятся только "
            "услуги.", name=self.name or _("Изделие"),
            spec=self.order_id.pmk_spec_id.name or _("(расчёт удалён)")))

    def _pmk_check_spec_lines(self, vals):
        """Запись другого значения в строку-изделие — ошибкой (шаг З-9)."""
        if spec_lines_allowed(self.env):
            return
        names = [name for name in SPEC_LOCKED_FIELDS if name in vals]
        if not names:
            return
        for line in self.filtered("pmk_from_spec"):
            for name in names:
                field = line._fields[name]
                old = line[name]
                new = vals[name]
                if field.type == "many2one":
                    same = (old.id or False) == (new or False)
                elif field.type in ("float", "monetary"):
                    same = abs((old or 0.0) - (new or 0.0)) < 1e-6
                elif field.type == "boolean":
                    same = bool(old) == bool(new)
                else:
                    same = (old or "") == (new or "")
                if not same:
                    raise line._pmk_spec_line_error()

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if (self.env.context.get(ADD_SERVICE) and "product_id" in fields_list
                and not res.get("product_id") and not res.get("display_type")):
            product = self.env["sale.order"]._pmk_extra_service_product()
            if product:
                res["product_id"] = product.id
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if not freeze_allowed(self.env):
            ids = {vals["order_id"] for vals in vals_list if vals.get("order_id")}
            self._pmk_check_not_snapshot(self.env["sale.order"].browse(ids))
        # Свежие позиции (без явного sequence от калькуляторов/быстрого ввода)
        # всегда ставим в самый конец счёта, а не в середину на дефолтный sequence=10.
        if not spec_lines_allowed(self.env):
            next_seq_by_order = {}
            for vals in vals_list:
                oid = vals.get("order_id")
                if not oid or vals.get("sequence") not in (None, False):
                    continue
                if oid not in next_seq_by_order:
                    existing = self.sudo().search(
                        [("order_id", "=", oid)], order="sequence desc", limit=1
                    )
                    next_seq_by_order[oid] = (existing.sequence if existing else 0) + 10
                vals["sequence"] = next_seq_by_order[oid]
                next_seq_by_order[oid] += 10
        # Строка без товара и без типа у счёта из расчёта — «Услуга».
        service = None
        for vals in vals_list:
            if (vals.get("order_id") and not vals.get("product_id")
                    and not vals.get("display_type") and not vals.get("is_downpayment")):
                order = self.env["sale.order"].browse(vals["order_id"])
                if order.pmk_spec_id or order.opportunity_id:
                    if service is None:
                        service = self.env["sale.order"]._pmk_extra_service_product()
                    if service:
                        vals["product_id"] = service.id
        return super().create(vals_list)

    def write(self, vals):
        self._pmk_check_not_snapshot()
        self._pmk_check_spec_lines(vals)
        if "pmk_adj_pct" in vals and "price_unit" not in vals and not self.env.context.get("pmk_adj_internal"):
            pct = float(vals.get("pmk_adj_pct") or 0.0)
            for line in self:
                if line.display_type or line.is_downpayment:
                    super(SaleOrderLine, line).write(vals)
                    continue
                base = line.pmk_adj_base_price if line.pmk_adj_base_price else (line.price_unit or 0.0)
                lvals = dict(vals)
                if not line.pmk_adj_base_price and base:
                    lvals["pmk_adj_base_price"] = base
                if base:
                    lvals["price_unit"] = float(round(base * (1.0 + pct / 100.0)))
                line.with_context(pmk_adj_internal=True).write(lvals)
            return True
        if "price_unit" in vals and "pmk_adj_pct" not in vals and not self.env.context.get("pmk_adj_internal"):
            vals = dict(vals)
            vals.setdefault("pmk_adj_base_price", float(vals.get("price_unit") or 0.0))
            vals.setdefault("pmk_adj_pct", 0.0)
        recalc_groups = self.env["pmk.dobor.batch"]
        if not self.env.context.get("pmk_dobor_batch_sync") and any(
            k in vals for k in ("product_uom_qty", "pmk_dobor_bends", "pmk_dobor_row_json")
        ):
            recalc_groups = self.mapped("pmk_dobor_group_id")
        res = super().write(vals)
        if recalc_groups:
            recalc_groups.recalc_prices()
        if ("price_unit" in vals or "product_uom_qty" in vals) and not spec_lines_allowed(self.env):
            for line in self:
                qty_int = max(1, int(round(line.product_uom_qty or 1)))
                if line.pmk_spec_product_id:
                    pvals = {}
                    if "price_unit" in vals:
                        pvals["price_customer_unit"] = line.price_unit
                    if "product_uom_qty" in vals:
                        pvals["qty"] = qty_int
                    if pvals:
                        line.pmk_spec_product_id.sudo().with_context(
                            pmk_orders_skip_spec_sync=True,
                            pmk_orders_spec_writing=True,
                        ).write(pvals)
                elif line.pmk_dobor_line_id:
                    dvals = {}
                    if "price_unit" in vals:
                        dvals["price_unit"] = line.price_unit
                    if "product_uom_qty" in vals:
                        dvals["qty"] = qty_int
                    if dvals:
                        line.pmk_dobor_line_id.sudo().with_context(
                            pmk_orders_skip_spec_sync=True,
                        ).write(dvals)
                elif line.pmk_vent_line_id:
                    vvals = {}
                    if "price_unit" in vals:
                        vvals["price_unit"] = line.price_unit
                    if "product_uom_qty" in vals:
                        vvals["qty"] = qty_int
                    if vvals:
                        line.pmk_vent_line_id.sudo().with_context(
                            pmk_orders_skip_spec_sync=True,
                        ).write(vvals)
        return res

    @api.ondelete(at_uninstall=False)
    def _pmk_unlink_except_revision(self):
        self._pmk_check_not_snapshot()

    def unlink(self):
        # При ручном удалении строки-изделия из счёта синхронно удаляем
        # связанную позицию в расчёте/доборке/вентзонтах, чтобы не было «двух правд».
        spec_prods = self.env["pmk.metal.spec.product"]
        dobor_lines = self.env["pmk.dobor.order.line"]
        vent_lines = self.env["pmk.vent.hood"]
        if not spec_lines_allowed(self.env):
            for line in self:
                if line.order_id.pmk_is_revision:
                    continue
                if line.pmk_spec_product_id:
                    spec_prods |= line.pmk_spec_product_id
                if line.pmk_dobor_line_id:
                    dobor_lines |= line.pmk_dobor_line_id
                if line.pmk_vent_line_id:
                    vent_lines |= line.pmk_vent_line_id
        recalc_groups = self.mapped("pmk_dobor_group_id")
        res = super().unlink()
        rem = recalc_groups.filtered(lambda g: g.exists() and g.line_ids)
        if rem:
            rem.recalc_prices()
        if spec_prods:
            spec_prods.sudo().with_context(
                pmk_orders_skip_spec_sync=True,
                pmk_orders_spec_writing=True,
            ).unlink()
        if dobor_lines:
            dobor_lines.sudo().with_context(pmk_orders_skip_spec_sync=True).unlink()
        if vent_lines:
            vent_lines.sudo().with_context(pmk_orders_skip_spec_sync=True).unlink()
        return res
