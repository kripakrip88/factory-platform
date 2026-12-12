# -*- coding: utf-8 -*-
"""Калькулятор комплектации 3D-забора (панельное ограждение + барьеры безопасности) в счёт (2026-12-11).

Предварительная версия с настраиваемой базой через датированный справочник «Нормативы 3D-забора»
(pmk.fence.settings):
  • Панели 3D (высота 1530–2930 мм, ширина 2500 / 3000 мм, пруток 3,5–5,0 мм, RAL / цинк);
  • Столбы 60×40 / 60×60 / 80×80: «В бетон» (высота + заглубление) или «На фланец (анкера)»
    (+ автоматический расчёт анкерных болтов);
  • Крепёж панелей: хомуты или скобы (3/4/5 шт на столб в зависимости от высоты) + заглушки;
  • Барьеры безопасности: Г-образные или V-образные кронштейны, СББ «Егоза» (Ø450–900 мм),
    натяжная/колючая проволока и скобы крепления;
  • Калитки и ворота (автоматически вычитаются из длины под панели).
"""
import math

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

PANEL_HEIGHTS = [
    ("1530", "1530 мм (1,5 м)"),
    ("1730", "1730 мм (1,7 м)"),
    ("2030", "2030 мм (2,0 м)"),
    ("2230", "2230 мм (2,2 м)"),
    ("2430", "2430 мм (2,4 м)"),
    ("2930", "2930 мм (2,9 м)"),
]

PANEL_WIDTHS = [
    ("2500", "2500 мм (2,5 м)"),
    ("3000", "3000 мм (3,0 м)"),
]

WIRE_DIAS = [
    ("3,5", "Ø3,5 мм"),
    ("4,0", "Ø4,0 мм"),
    ("4,5", "Ø4,5 мм"),
    ("5,0", "Ø5,0 мм"),
]

MOUNT_TYPES = [
    ("concrete", "В бетон (в грунт)"),
    ("flange", "На фланец (под анкера)"),
]

POST_SECTIONS = [
    ("60×40", "60×40 мм"),
    ("60×60", "60×60 мм"),
    ("80×80", "80×80 мм"),
]

FASTENER_TYPES = [
    ("clamp", "Хомут"),
    ("bracket", "Скоба + болт/саморез"),
]

BARRIER_TYPES = [
    ("none", "Без барьера безопасности"),
    ("g_sbb", "Г-образный кронштейн + СББ"),
    ("v_sbb", "V-образный кронштейн + СББ"),
    ("g_wire", "Г-образный кронштейн + колючая проволока"),
]

SBB_DIAS = [
    ("450", "Ø450 мм"),
    ("500", "Ø500 мм"),
    ("600", "Ø600 мм"),
    ("900", "Ø900 мм"),
]


class FenceInvoiceWizard(models.TransientModel):
    _name = "pmk.fence.invoice.wizard"
    _description = "Подбор комплектации 3D-забора в счёт"

    order_id = fields.Many2one("sale.order", "Счёт", required=True, ondelete="cascade")
    currency_id = fields.Many2one(related="order_id.currency_id")
    settings_id = fields.Many2one(
        "pmk.fence.settings", "Нормативы",
        default=lambda self: self._default_settings(),
        help="Справочник норм расчёта и базовых цен 3D-забора (Справочники → Нормативы 3D-забора).",
    )

    # ── Параметры периметра и панелей ────────────────────────────────────
    perimeter_m = fields.Float("Длина ограждения, м", digits=(10, 1), default=100.0)
    closed_loop = fields.Boolean(
        "Замкнутый периметр", default=False,
        help="Если замкнутый контур — число столбов равно числу панелей; иначе панелей + 1.",
    )
    panel_height = fields.Selection(PANEL_HEIGHTS, "Высота панели", required=True, default="2030")
    panel_width = fields.Selection(PANEL_WIDTHS, "Ширина панели", required=True, default="2500")
    wire_dia = fields.Selection(WIRE_DIAS, "Диаметр прутка", required=True, default="4,0")
    coating_id = fields.Many2one(
        "pmk.dobor.coating", "Цвет покрытия", required=True,
        default=lambda self: self._default_coating(),
    )
    show_all_colors = fields.Boolean(
        "Все цвета", default=False,
        help="Выкл. — только избранные цвета справочника; Вкл. — расширенный список всех цветов RAL.",
    )

    # ── Столбы и крепёж ──────────────────────────────────────────────────
    mount_type = fields.Selection(MOUNT_TYPES, "Монтаж столбов", required=True, default="concrete")
    post_section = fields.Selection(POST_SECTIONS, "Сечение столба", required=True, default="60×60")
    fastener_type = fields.Selection(FASTENER_TYPES, "Крепёж панели", required=True, default="clamp")

    # ── Барьер безопасности ──────────────────────────────────────────────
    barrier_type = fields.Selection(BARRIER_TYPES, "Барьер безопасности", required=True, default="none")
    sbb_dia = fields.Selection(SBB_DIAS, "Диаметр СББ", default="500")

    # ── Входные группы (вычитаются из длины под панели) ──────────────────
    wicket_qty = fields.Integer("Калитки, шт", default=0)
    wicket_width_mm = fields.Integer("Ширина калитки, мм", default=1000)
    gate_qty = fields.Integer("Ворота, шт", default=0)
    gate_width_mm = fields.Integer("Ширина ворот, мм", default=4000)

    # ── Сводка и таблица комплектации ────────────────────────────────────
    summary_text = fields.Char("Сводка", compute="_compute_summary")
    line_ids = fields.One2many("pmk.fence.invoice.wizard.line", "wizard_id", string="Комплектация")
    amount_total = fields.Float("Итого по комплектации, ₽", digits=(12, 2), compute="_compute_totals")

    def _order_day(self):
        order_id = self.env.context.get("default_order_id")
        order = self.order_id or (self.env["sale.order"].browse(order_id) if order_id else self.env["sale.order"])
        return (
            fields.Date.to_date(order.date_order)
            if order and order.date_order
            else fields.Date.context_today(self)
        )

    def _default_settings(self):
        return self.env["pmk.fence.settings"]._get_current(self._order_day()).id

    def _default_coating(self):
        Coating = self.env["pmk.dobor.coating"]
        rec = Coating.search([("ral_code", "=", "6005")], limit=1)
        if not rec:
            rec = Coating.search([("is_favorite", "=", True)], limit=1) or Coating.search([], limit=1)
        return rec.id

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if "line_ids" in fields_list and not res.get("line_ids"):
            settings = self.env["pmk.fence.settings"].browse(res.get("settings_id")) if res.get("settings_id") else self.env["pmk.fence.settings"]._get_current()
            coat = self.env["pmk.dobor.coating"].browse(res.get("coating_id")) if res.get("coating_id") else self.env["pmk.dobor.coating"].browse(self._default_coating())
            lines = self._build_kit_vals(
                settings=settings,
                perimeter_m=res.get("perimeter_m", 100.0),
                closed_loop=res.get("closed_loop", False),
                panel_height=res.get("panel_height", "2030"),
                panel_width=res.get("panel_width", "2500"),
                wire_dia=res.get("wire_dia", "4,0"),
                color=coat.name if coat else "RAL 6005",
                mount_type=res.get("mount_type", "concrete"),
                post_section=res.get("post_section", "60×60"),
                fastener_type=res.get("fastener_type", "clamp"),
                barrier_type=res.get("barrier_type", "none"),
                sbb_dia=res.get("sbb_dia", "500"),
                wicket_qty=res.get("wicket_qty", 0),
                wicket_width_mm=res.get("wicket_width_mm", 1000),
                gate_qty=res.get("gate_qty", 0),
                gate_width_mm=res.get("gate_width_mm", 4000),
            )
            res["line_ids"] = [Command.create(v) for v in lines]
        return res

    @api.model
    def _build_kit_vals(
        self, settings, perimeter_m, closed_loop, panel_height, panel_width,
        wire_dia, color, mount_type, post_section, fastener_type,
        barrier_type, sbb_dia, wicket_qty, wicket_width_mm, gate_qty, gate_width_mm,
    ):
        """Сформировать список строк комплектации по параметрам и нормативам."""
        perim = max(0.0, float(perimeter_m or 0.0))
        if perim <= 0:
            return []
        h_mm = int(panel_height or 2030)
        w_mm = int(panel_width or 2500)
        w_m = w_mm / 1000.0
        w_cnt = max(0, int(wicket_qty or 0))
        g_cnt = max(0, int(gate_qty or 0))
        openings_m = (w_cnt * max(0, int(wicket_width_mm or 1000)) + g_cnt * max(0, int(gate_width_mm or 4000))) / 1000.0
        net_fence_m = max(0.0, perim - openings_m)

        panels = int(math.ceil(net_fence_m / w_m - 1e-9)) if net_fence_m > 0 else 0
        posts = panels if closed_loop else (panels + 1 if panels > 0 else 0)
        fast_per_post = settings._fasteners_per_post(h_mm) if settings else 4
        fasteners_qty = posts * fast_per_post

        seq = 10
        out = []

        def _add(key, name, qty, uom_code, price):
            nonlocal seq
            if qty <= 0:
                return
            out.append({
                "sequence": seq,
                "item_key": key,
                "include": True,
                "name": name,
                "qty": qty,
                "uom_code": uom_code,
                "price_unit": float(price or 0.0),
            })
            seq += 10

        # 1. Панели 3D
        _add(
            "panel",
            "Панель 3D %d×%d мм, пруток Ø%s мм, ячейка 50×200 мм, %s" % (h_mm, w_mm, wire_dia, color),
            panels, "pcs", settings.price_panel if settings else 0.0,
        )

        # 2. Столбы (в бетон или на фланец)
        if mount_type == "flange":
            post_len = h_mm + (settings.flange_extra_mm if settings else 100)
            _add(
                "post",
                "Столб %s мм, L=%d мм с фланцем (под анкера), %s" % (post_section, post_len, color),
                posts, "pcs", settings.price_post_flange if settings else 0.0,
            )
            anchors_per = max(2, settings.anchors_per_flange if settings else 4)
            _add(
                "anchor",
                "Анкерный болт М10×100 (крепление фланца столба)",
                posts * anchors_per, "pcs", settings.price_anchor if settings else 0.0,
            )
        else:
            post_len = h_mm + (settings.embed_depth_mm if settings else 1000)
            _add(
                "post",
                "Столб %s мм, L=%d мм (под бетонирование), %s" % (post_section, post_len, color),
                posts, "pcs", settings.price_post_concrete if settings else 0.0,
            )

        # 3. Крепёж панелей к столбу
        fast_label = (
            "Хомут крепления панели к столбу %s мм, %s" % (post_section, color)
            if fastener_type == "clamp"
            else "Скоба крепления панели с болтом/саморезом, %s" % color
        )
        _add("fastener", fast_label, fasteners_qty, "pcs", settings.price_fastener if settings else 0.0)

        # 4. Заглушки на столбы (если нет кронштейна навершия)
        if barrier_type == "none":
            _add(
                "cap",
                "Заглушка пластиковая на столб %s мм" % post_section,
                posts, "pcs", settings.price_cap if settings else 0.0,
            )

        # 5. Барьер безопасности (кронштейны + СББ / проволока + скобы)
        if barrier_type in ("g_sbb", "v_sbb", "g_wire") and posts > 0:
            is_v = barrier_type == "v_sbb"
            _add(
                "bracket",
                "Кронштейн %s для барьера безопасности на столб %s мм, %s" % (
                    "V-образный" if is_v else "Г-образный", post_section, color
                ),
                posts, "pcs",
                (settings.price_bracket_v if is_v else settings.price_bracket_g) if settings else 0.0,
            )
            strands = max(1, settings.wire_strands if settings else 2)
            if barrier_type in ("g_sbb", "v_sbb"):
                roll_m = max(1.0, float(settings.sbb_roll_m if settings else 10.0))
                rolls = int(math.ceil(perim / roll_m - 1e-9))
                _add(
                    "sbb",
                    "СББ «Егоза» Ø%s мм (бухта %g м)" % (sbb_dia or "500", roll_m),
                    rolls, "pcs", settings.price_sbb_roll if settings else 0.0,
                )
                _add(
                    "wire",
                    "Проволока натяжная оцинкованная (%d нитки)" % strands,
                    int(math.ceil(perim * strands)), "m", settings.price_wire_m if settings else 0.0,
                )
                clips_per_m = max(1, settings.sbb_clips_per_m if settings else 5)
                _add(
                    "sbb_clip",
                    "Скоба крепления СББ оцинкованная",
                    int(math.ceil(perim * clips_per_m)), "pcs", settings.price_sbb_clip if settings else 0.0,
                )
            else:
                _add(
                    "wire",
                    "Проволока колючая оцинкованная (%d нитки)" % strands,
                    int(math.ceil(perim * strands)), "m", settings.price_wire_m if settings else 0.0,
                )

        # 6. Калитки и ворота
        if w_cnt > 0:
            _add(
                "wicket",
                "Калитка 3D %d×%d мм (рама, замок, петли, столбы), %s" % (h_mm, wicket_width_mm or 1000, color),
                w_cnt, "pcs", settings.price_wicket if settings else 0.0,
            )
        if g_cnt > 0:
            _add(
                "gate",
                "Ворота распашные 3D %d×%d мм (2 створки, засов, петли, столбы), %s" % (h_mm, gate_width_mm or 4000, color),
                g_cnt, "pcs", settings.price_gate if settings else 0.0,
            )
        return out

    @api.onchange(
        "settings_id", "perimeter_m", "closed_loop",
        "panel_height", "panel_width", "wire_dia", "coating_id",
        "mount_type", "post_section", "fastener_type",
        "barrier_type", "sbb_dia",
        "wicket_qty", "wicket_width_mm", "gate_qty", "gate_width_mm",
    )
    def _onchange_recalc_kit(self):
        settings = self.settings_id or self.env["pmk.fence.settings"]._get_current(self._order_day())
        # Сохраняем цены, если пользователь уже успел вписать их руками по ключу item_key
        manual_prices = {l.item_key: l.price_unit for l in self.line_ids if l.item_key and l.price_unit}
        vals_list = self._build_kit_vals(
            settings=settings,
            perimeter_m=self.perimeter_m,
            closed_loop=self.closed_loop,
            panel_height=self.panel_height,
            panel_width=self.panel_width,
            wire_dia=self.wire_dia,
            color=self.coating_id.name if self.coating_id else "",
            mount_type=self.mount_type,
            post_section=self.post_section,
            fastener_type=self.fastener_type,
            barrier_type=self.barrier_type,
            sbb_dia=self.sbb_dia,
            wicket_qty=self.wicket_qty,
            wicket_width_mm=self.wicket_width_mm,
            gate_qty=self.gate_qty,
            gate_width_mm=self.gate_width_mm,
        )
        for v in vals_list:
            if not v["price_unit"] and v["item_key"] in manual_prices:
                v["price_unit"] = manual_prices[v["item_key"]]
        self.line_ids = [Command.clear()] + [Command.create(v) for v in vals_list]

    @api.depends("perimeter_m", "wicket_qty", "wicket_width_mm", "gate_qty", "gate_width_mm", "line_ids.include")
    def _compute_summary(self):
        for w in self:
            perim = w.perimeter_m or 0.0
            openings = ((w.wicket_qty or 0) * (w.wicket_width_mm or 0) + (w.gate_qty or 0) * (w.gate_width_mm or 0)) / 1000.0
            net_m = max(0.0, perim - openings)
            cnt = len(w.line_ids.filtered(lambda l: l.include and l.qty > 0))
            if openings > 0:
                w.summary_text = _("Периметр %g м (проёмы %g м → под панели %g м) · позиций в счёт: %d") % (
                    perim, round(openings, 1), round(net_m, 1), cnt,
                )
            else:
                w.summary_text = _("Периметр %g м · позиций в счёт: %d") % (perim, cnt)

    @api.depends("line_ids.include", "line_ids.price_total")
    def _compute_totals(self):
        for w in self:
            w.amount_total = sum(l.price_total for l in w.line_ids if l.include)

    def action_open_settings(self):
        """Открыть справочник нормативов 3D-забора."""
        self.ensure_one()
        rec = self.settings_id or self.env["pmk.fence.settings"]._get_current(self._order_day())
        return {
            "type": "ir.actions.act_window",
            "name": _("Нормативы 3D-забора"),
            "res_model": "pmk.fence.settings",
            "res_id": rec.id,
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "current",
        }

    def action_add_to_invoice(self):
        self.ensure_one()
        picked = self.line_ids.filtered(lambda l: l.include and l.qty > 0 and l.name)
        if not picked:
            raise UserError(_("Отметьте хотя бы одну позицию с количеством > 0."))
        tmpl = self.env.ref("pmk_orders.product_fence_typical", raise_if_not_found=False)
        product = tmpl.product_variant_id if tmpl else self.env["sale.order"]._pmk_extra_service_product()
        uom_unit = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        uom_meter = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)

        cmds = []
        for l in picked.sorted("sequence"):
            vals = {
                "product_id": product.id,
                "name": l.name,
                "product_uom_qty": l.qty,
                "price_unit": l.price_unit,
            }
            if l.uom_code == "m" and uom_meter:
                vals["product_uom_id"] = uom_meter.id
            elif uom_unit:
                vals["product_uom_id"] = uom_unit.id
            cmds.append(Command.create(vals))
        self.order_id.write({"order_line": cmds})
        return {"type": "ir.actions.act_window_close"}


class FenceInvoiceWizardLine(models.TransientModel):
    _name = "pmk.fence.invoice.wizard.line"
    _description = "Строка комплектации 3D-забора"
    _order = "sequence, id"

    wizard_id = fields.Many2one("pmk.fence.invoice.wizard", required=True, ondelete="cascade")
    sequence = fields.Integer(default=10)
    item_key = fields.Char("Ключ")
    include = fields.Boolean("В счёт", default=True)
    name = fields.Char("Позиция комплектации", required=True)
    qty = fields.Float("Кол-во", digits=(10, 1), default=1.0)
    uom_code = fields.Selection([("pcs", "шт"), ("m", "м")], "Ед.", default="pcs")
    price_unit = fields.Float("Цена, ₽", digits=(12, 2), default=0.0)
    price_total = fields.Float("Сумма, ₽", digits=(12, 2), compute="_compute_price_total")

    @api.depends("qty", "price_unit")
    def _compute_price_total(self):
        for l in self:
            l.price_total = round((l.qty or 0.0) * (l.price_unit or 0.0), 2)


class SaleOrderFencePicker(models.Model):
    _inherit = "sale.order"

    def pmk_picker_menu(self):
        items = super().pmk_picker_menu()
        items.append({
            "key": "fence3d",
            "label": _("3D-забор (комплектация)"),
            "icon": "fa-th",
            "method": "action_pmk_add_fence_wizard",
        })
        return items

    def action_pmk_add_fence_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Комплектация 3D-забора"),
            "res_model": "pmk.fence.invoice.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {"default_order_id": self.id},
        }
