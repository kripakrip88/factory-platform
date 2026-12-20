# -*- coding: utf-8 -*-
"""«Заявка на металл» — штатный заказ поставщику (шаг З-4).

Черновик заказа поставщику, собранный из технического расчёта (кнопка
«Заявка на металл», metal_request.py). Окно штатное — «Закупки»; здесь только
то, что заявка знает о заказе клиента:

  • технический расчёт, из которого собрана (pmk_tech_spec_id);
  • счёт покупателю, сделка и строка планировщика «Заказы в работе» —
    чтобы карточка 5 («Материал пришёл») поставила в строке «Металл:
    получен», а «Связи» нарисовали цепочку. Ссылки пишет только код
    (readonly), copy=False: копия заказа — уже не заявка этого расчёта;
  • клиент (хранится — для списка, поиска и группировки «Заявок»);
  • «Поставщик не выбран» — служебный контрагент позиций без цены в
    прайсах (data/partner.xml): признак для фильтра и плашки в форме.

Строка заказа помнит ключ позиции расчёта (pmk_request_key: товар, у листа
ещё габарит) — по нему повторная «Заявка на металл» обновляет черновик, а
не плодит второй.

И помнит, что записала заявка в последний раз (pmk_request_qty / _price /
_name, доводка шага З-4). Снабженец поправил черновик — округлил прокат до
целых хлыстов, вписал договорную цену, своё описание — значение строки
отличается от записанного: повтор это поле не перезаписывает, а расхождение
количества показывает плашкой технического расчёта. Признак «Состав
изменился после заявки» считается от записанного инженером, а не от
текущего количества строки: правка снабженца его не включает.

Слова: над номером и в меню — «Заявка на металл» (свой вид); состояние —
теми же словами, что строка состояния штатной формы (с шага З-6, 09.10.2026:
«Заявка», «Заявка отправлена», «Заказ поставщику», «Отменён»), иначе у одной
стадии одного документа два названия — в списке одно, в форме другое.
"""
import html as _html

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

NO_SUPPLIER = "pmk_tech.partner_no_supplier"

# Служебные товары «Позиция на разнос» (шаг З-10): позиции, которой нет в
# справочнике (завели из расчёта), карточки товара нет, а строке заказа
# поставщику товар обязателен. Название из чертежа — в описании строки (его
# видит поставщик), количество — в единице вида: метры, листы, штуки. После
# разноса справочника повторная «Заявка на металл» ставит настоящий товар.
# Своя карточка на позицию — нет: черновик инженера с опечаткой плодил бы
# номенклатуру (карточку заводит «Принять в справочник», pmk_bridge).
PENDING_PRODUCTS = {
    "linear": ("product_pending_linear", "Позиция на разнос (прокат)",
               "uom.product_uom_meter", "PND-PROKAT", "pmk_bridge.categ_rolled"),
    "sheet": ("product_pending_sheet", "Позиция на разнос (лист)",
              "uom.product_uom_unit", "PND-LIST", "pmk_bridge.categ_sheet"),
    "fastener": ("product_pending_fastener", "Позиция на разнос (метиз)",
                 "uom.product_uom_unit", "PND-METIZ", "pmk_bridge.categ_hw"),
}
PENDING_LABEL = "на разнос"

# Допуск сравнения количеств и цен (метры и рубли — до сотых).
EPS = 0.005


def resolved_pending(line):
    """Строка «на разнос» заявки, ушедшей поставщику, позицию которой уже
    разнесли (шаг З-10): ключ переписан на настоящую позицию
    (pending_rekey.py). Повтор «Заявки на металл» вычитает её количество из
    потребности (metal_request.py, _pmk_ordered_pending)."""
    key = line.pmk_request_key or ""
    return (bool(line.pmk_pending) and bool(key) and ":pending:" not in key
            and line.order_id.state not in ("draft", "cancel"))

# Состояние заявки (список «Заявки на металл», «Связи», плашка расхождения в
# техническом расчёте). Слова — как в строке состояния формы заказа
# поставщику (файл слов pmk_theme/i18n_words/purchase.po и DATA_WORDS, шаг
# З-6): одно понятие — одно слово; тест pmk_tech test_step_z6
# test_russian_words сверяет. Свой словарь, а не подпись выбора: «Материал
# пришёл» подменяет состояние (ниже), «На согласовании» — как фильтр списка
# (при двойном утверждении; на бою выключено, в строке состояния ядро пишет
# «К согласованию»). Цвет плашки в списке повторён словом.
REQUEST_STATE_LABELS = {
    "draft": "Заявка",
    "sent": "Заявка отправлена",
    "to approve": "На согласовании",
    "purchase": "Заказ поставщику",
    "done": "Заказ поставщику",
    "cancel": "Отменён",
}
# Слово кнопки «Материал пришёл» (шаг З-5): заявка — не только металл, но и
# крепёж, краска. В планировщике то же понятие — «Металл: Получен».
METAL_ARRIVED_LABEL = "Материал пришёл"
# Состояния, в которых заказ уже заказан и отметка прихода считается: у
# черновика и отменённого её нет (черновик ещё не заказан).
ARRIVAL_STATES = ("sent", "to approve", "purchase")

# Контекст «не пересчитывать „Металл“ строки планировщика на этой записи
# заказа» (шаг З-5, metal_arrival.py): пересчёт делает тот, кто его ставит.
SKIP_REFRESH = "pmk_skip_metal_refresh"


class PurchaseOrderTech(models.Model):
    _inherit = "purchase.order"

    pmk_org_id = fields.Many2one(
        "pmk.org", "Наша организация",
        default=lambda self: self._default_pmk_org_id(),
        ondelete="restrict", index=True,
        help="Организация, на которую поставщик выставляет счёт (её реквизиты прикрепляются к письму).")
    pmk_tech_spec_id = fields.Many2one(
        "pmk.metal.spec", "Технический расчёт", index=True, ondelete="set null",
        copy=False, readonly=True,
        help="Из какого технического расчёта собрана заявка на металл.")
    pmk_sale_order_id = fields.Many2one(
        "sale.order", "Счёт покупателю", index=True, ondelete="set null",
        copy=False, readonly=True,
        help="Под какой заказ клиента покупаем металл.")
    pmk_deal_id = fields.Many2one(
        "crm.lead", "Сделка", index=True, ondelete="set null", copy=False,
        readonly=True)
    pmk_deal_number = fields.Char(related="pmk_deal_id.pmk_number", string="Номер сделки")
    pmk_task_id = fields.Many2one(
        "project.task", "Заказ в работе", index=True, ondelete="set null",
        copy=False, readonly=True,
        help="Строка планировщика «Заказы в работе»: после заявки — «Ждём "
             "металл», после прихода металла — «Металл: получен».")
    pmk_client_id = fields.Many2one(
        "res.partner", "Контрагент", compute="_compute_pmk_client_id", store=True,
        index=True, help="Клиент счёта покупателю (без счёта — сделки).")
    pmk_no_supplier = fields.Boolean(
        "Поставщик не выбран", compute="_compute_pmk_no_supplier", store=True,
        help="Позиции без цены в прайсах (в городе нет): выберите поставщика "
             "в черновике — цены строк перечитаются по его прайсу.")
    pmk_is_supply = fields.Boolean(
        "Снабжение (расходники)", index=True, copy=False,
        help="Заявка на снабжение / расходники из Telegram-бота.")
    pmk_supply_author = fields.Char("Заявитель (цех)", copy=False)
    pmk_supply_urgency = fields.Selection(
        [("normal", "Обычно"), ("urgent", "Срочно")],
        string="Срочность", default="normal", copy=False)
    pmk_request_state_label = fields.Char(
        "Состояние заявки", compute="_compute_pmk_request_state_label")
    # Шаг З-10: строки позиций «на разнос» — плашка над заголовком и колонка
    # «Разнос» в строках (только когда такие строки есть).
    pmk_pending_line_count = fields.Integer(
        "Позиций на разнос", compute="_compute_pmk_pending_line_count")

    @api.model
    def _default_pmk_org_id(self):
        Org = self.env["pmk.org"].sudo()
        return Org.search([("is_default", "=", True)], limit=1) or Org.search([], limit=1)

    def _pmk_effective_org(self):
        self.ensure_one()
        return (
            self.pmk_org_id
            or self.pmk_sale_order_id.pmk_org_id
            or self.pmk_tech_spec_id.pmk_org_id
            or self._default_pmk_org_id()
        )

    def _pmk_rfq_email_body(self, org):
        """Сформировать тело письма поставщику со списком позиций и подписью текущего пользователя."""
        self.ensure_one()
        org_part = ""
        if org:
            org_name = _html.escape(org.name or "")
            inn_part = f" (ИНН {_html.escape(org.inn)})" if org.inn else ""
            org_part = f" на организацию <b>{org_name}</b>{inn_part}"

        rows_html = []
        idx = 0
        for line in self.order_line:
            if line.display_type:
                continue
            idx += 1
            raw_name = (line.name or line.product_id.display_name or "").strip()
            # Убираем дублирование артикула в квадратных скобках, если есть
            name_esc = _html.escape(raw_name).replace("\n", "<br/>")
            extras = []
            if line.pmk_gost and line.pmk_gost not in raw_name:
                extras.append(_html.escape(line.pmk_gost))
            if line.pmk_format and line.pmk_format not in raw_name:
                extras.append(_html.escape(line.pmk_format))
            if extras:
                name_esc += f" <span style='color:#6b7280;'>({', '.join(extras)})</span>"

            qty = line.product_qty
            qty_str = f"{qty:g}" if qty == int(qty) else f"{qty:.3f}".rstrip("0").rstrip(".")
            uom = _html.escape(line.product_uom_id.name or "шт")
            weight_str = ""
            if getattr(line, "pmk_weight_kg", 0):
                w = line.pmk_weight_kg
                weight_str = f" ({w:g} кг)" if w == int(w) else f" ({w:.1f} кг)"

            rows_html.append(
                f"<tr>"
                f"<td style='padding:6px 10px;border:1px solid #d1d5db;text-align:center;'>{idx}</td>"
                f"<td style='padding:6px 10px;border:1px solid #d1d5db;'>{name_esc}</td>"
                f"<td style='padding:6px 10px;border:1px solid #d1d5db;white-space:nowrap;text-align:right;'>"
                f"<b>{qty_str} {uom}</b>{weight_str}</td>"
                f"</tr>"
            )

        table_html = (
            "<table style='border-collapse:collapse;width:100%;max-width:760px;margin:12px 0;font-size:14px;'>"
            "<thead><tr style='background:#f3f4f6;'>"
            "<th style='padding:6px 10px;border:1px solid #d1d5db;width:36px;text-align:center;'>№</th>"
            "<th style='padding:6px 10px;border:1px solid #d1d5db;text-align:left;'>Наименование</th>"
            "<th style='padding:6px 10px;border:1px solid #d1d5db;text-align:right;white-space:nowrap;'>Количество</th>"
            "</tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody>"
            "</table>"
        ) if rows_html else ""

        note_text = html2plaintext(getattr(self, "note", False) or "").strip()
        note_html = (
            f"<p><b>Комментарий:</b> {_html.escape(note_text).replace(chr(10), '<br/>')}</p>"
            if note_text else ""
        )

        req_line = (
            f"<p>Карточка реквизитов <b>{_html.escape(org.name)}</b> во вложении.</p>"
            if org else ""
        )

        # Подпись текущего пользователя (никогда не OdooBot/system)
        user = self.env.user
        sig_html = ""
        if user and not user._is_superuser() and user.signature and html2plaintext(user.signature).strip():
            sig_html = f"<br/>{user.signature}"
        elif user and user.signature and html2plaintext(user.signature).strip():
            sig_html = f"<br/>{user.signature}"
        elif user and user.name:
            sig_html = f"<p>С уважением,<br/>{_html.escape(user.name)}</p>"

        return (
            f"<p>Добрый день!</p>"
            f"<p>Просим выставить счёт{org_part} по следующим позициям:</p>"
            f"{table_html}"
            f"{note_html}"
            f"{req_line}"
            f"{sig_html}"
        )

    def action_rfq_send(self):
        """Открыть окно письма поставщику: позиции текстом в теле, без PDF заявки,
        подпись текущего пользователя и вложение с реквизитами выбранной организации."""
        self.ensure_one()
        org = self._pmk_effective_org()
        if org and not self.pmk_org_id:
            self.pmk_org_id = org.id

        attachment_ids = []
        if org:
            req_att = org.pmk_requisites_attachment()
            if req_att:
                attachment_ids.append(req_att.id)

        subject = f"Заявка на поставку {self.name}" + (f" — {org.name}" if org else "")
        body = self._pmk_rfq_email_body(org)

        # Отправляем заявки поставщикам строго с zakaz@pmkpark.ru (Beget SMTP)
        zakaz_srv = self.env["ir.mail_server"].sudo().search(
            [("active", "=", True), ("smtp_user", "=", "zakaz@pmkpark.ru")], limit=1
        )
        sender_email = (zakaz_srv.smtp_user if zakaz_srv else "zakaz@pmkpark.ru")
        email_from = f"ПМК ПАРК <{sender_email}>"

        compose_form = self.env.ref("mail.email_compose_message_wizard_form", raise_if_not_found=False)
        ctx = dict(self.env.context or {})
        ctx.update({
            "default_model": "purchase.order",
            "default_res_ids": self.ids,
            "default_composition_mode": "comment",
            "default_partner_ids": self.partner_id.ids if self.partner_id else [],
            "default_email_from": email_from,
            "default_subject": subject,
            "default_body": body,
            "default_attachment_ids": [(6, 0, attachment_ids)],
            "default_email_layout_xmlid": False,
            "email_notification_allow_footer": False,
            "force_email": True,
            "hide_mail_template_management_options": True,
            "mark_rfq_as_sent": True,
        })
        if zakaz_srv:
            ctx["default_mail_server_id"] = zakaz_srv.id
        return {
            "name": _("Отправить заявку поставщику"),
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "res_model": "mail.compose.message",
            "views": [(compose_form.id if compose_form else False, "form")],
            "view_id": compose_form.id if compose_form else False,
            "target": "new",
            "context": ctx,
        }

    def action_pmk_split_supply_by_supplier(self):
        """Разбить сводную заявку на снабжение с разделами-поставщиками на отдельные заявки поставщикам."""
        self.ensure_one()
        PO = self.env["purchase.order"].sudo()
        Partner = self.env["res.partner"].sudo()
        no_supplier = self._pmk_no_supplier_partner(create=True)

        groups = []
        cur_partner = None
        cur_lines = []

        for line in self.order_line.sorted("sequence"):
            if line.display_type == "line_section":
                if cur_lines:
                    groups.append((cur_partner or no_supplier, cur_lines))
                    cur_lines = []
                sec_name = (line.name or "").strip()
                p = Partner.search([("name", "=", sec_name)], limit=1) if sec_name else Partner
                if not p and sec_name:
                    p = Partner.search([("name", "ilike", sec_name)], limit=1)
                cur_partner = p or no_supplier
                continue
            if line.display_type:
                continue
            if not cur_partner:
                seller = line.product_id.seller_ids[:1]
                cur_partner = seller.partner_id if seller and seller.partner_id else (self.partner_id or no_supplier)
            cur_lines.append(line)

        if cur_lines:
            groups.append((cur_partner or no_supplier, cur_lines))

        if len(groups) <= 1:
            if groups and groups[0][0] and self.partner_id != groups[0][0]:
                self.partner_id = groups[0][0].id
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Один поставщик"),
                    "message": _("В заявке позиции одного поставщика — можно сразу нажать «Отправить заявку поставщику»."),
                    "type": "info",
                    "sticky": False,
                },
            }

        created = PO.browse()
        for partner, lines in groups:
            line_cmds = [
                (0, 0, {
                    "product_id": l.product_id.id,
                    "name": l.name,
                    "product_qty": l.product_qty,
                    "product_uom_id": l.product_uom_id.id,
                    "price_unit": l.price_unit,
                    "date_planned": l.date_planned or fields.Datetime.now(),
                })
                for l in lines
            ]
            vals = {
                "partner_id": partner.id,
                "pmk_org_id": self.pmk_org_id.id if self.pmk_org_id else False,
                "origin": f"{self.origin or self.name} ({partner.name})",
                "pmk_is_supply": True,
                "pmk_supply_author": self.pmk_supply_author,
                "pmk_supply_urgency": self.pmk_supply_urgency,
                "order_line": line_cmds,
            }
            if getattr(self, "note", False):
                vals["note"] = self.note
            created |= PO.create(vals)

        return {
            "name": _("Заявки поставщикам из %s", self.name),
            "type": "ir.actions.act_window",
            "res_model": "purchase.order",
            "view_mode": "list,form",
            "domain": [("id", "in", created.ids)],
            "target": "current",
        }

    @api.depends("order_line.pmk_pending")
    def _compute_pmk_pending_line_count(self):
        for order in self:
            order.pmk_pending_line_count = len(order.order_line.filtered("pmk_pending"))

    @api.depends("pmk_sale_order_id.partner_id", "pmk_deal_id.partner_id")
    def _compute_pmk_client_id(self):
        for order in self:
            partner = order.pmk_sale_order_id.partner_id or order.pmk_deal_id.partner_id
            order.pmk_client_id = partner.commercial_partner_id

    @api.depends("partner_id")
    def _compute_pmk_no_supplier(self):
        placeholder = self._pmk_no_supplier_partner(create=False)
        for order in self:
            order.pmk_no_supplier = bool(placeholder) and order.partner_id == placeholder

    @api.depends("state", "pmk_metal_date", "pmk_is_supply")
    def _compute_pmk_request_state_label(self):
        # «Материал пришёл» — отметка снабженца (шаг З-5, metal_arrival.py);
        # только у заказанного (черновик, отменённый — их слово).
        for order in self:
            if order.pmk_metal_date and order.state in ARRIVAL_STATES:
                order.pmk_request_state_label = METAL_ARRIVED_LABEL
                continue
            if order.pmk_is_supply and order.state == "draft":
                order.pmk_request_state_label = "Снабжение"
                continue
            order.pmk_request_state_label = REQUEST_STATE_LABELS.get(order.state, order.state or "")

    @api.model
    def _pmk_no_supplier_partner(self, create=True):
        """Служебный «Поставщик не выбран». Удалили запись — заводим заново
        (архивной, как в data/partner.xml): заявка без контрагента не
        сохранится, а позиции без цены не должны пропасть молча."""
        partner = self.env.ref(NO_SUPPLIER, raise_if_not_found=False)
        if partner or not create:
            return partner or self.env["res.partner"]
        partner = self.env["res.partner"].sudo().create({
            "name": "Поставщик не выбран", "is_company": True, "active": False})
        self.env["ir.model.data"].sudo().create({
            "module": "pmk_tech", "name": "partner_no_supplier", "model": "res.partner",
            "res_id": partner.id, "noupdate": True})
        return partner.with_env(self.env)

    def pmk_catalog_add(self, key, opts=None):
        """Каталог материалов: добавляет позицию справочника строкой заявки с учётом
        выбранного количества / хлыстов / формата листа. Если заявка уже разбита по разделам —
        сразу пересортировывает, чтобы позиция попала в свой раздел (а не в первый попавшийся)."""
        self.ensure_one()
        self.check_access("write")
        if self.state not in ("draft", "sent"):
            raise UserError(_("Строки добавляются в заявку, пока её не подтвердили."))
        model, _sep, ident = (key or "").partition(":")
        name = {"profile": "pmk.metal.profile", "sheet": "pmk.metal.sheet", "fastener": "pmk.metal.fastener"}.get(model)
        rec = self.env[name].browse(int(ident)).exists() if name and ident.isdigit() else None
        if not rec:
            raise UserError(_("Позиция не найдена — обновите каталог."))

        opts = opts if isinstance(opts, dict) else {}
        qty = float(opts.get("qty") or 0)
        fmt_suffix = ""
        if model == "profile":
            whips = int(opts.get("whips") or 0)
            whip_len = float(opts.get("whip_len") or 0)
            if whips > 0 and whip_len > 0:
                qty = round(whips * whip_len, 3)
                wl_str = str(int(whip_len)) if whip_len.is_integer() else str(whip_len).replace(".", ",")
                fmt_suffix = f"{whips} хл. × {wl_str} м"
        elif model == "sheet":
            sheets = int(opts.get("sheets") or 0)
            sheet_fmt = (opts.get("sheet_fmt") or "").strip()
            if sheets > 0:
                qty = float(sheets)
                if sheet_fmt:
                    fmt_suffix = f"{sheets} л. {sheet_fmt}"
        if qty <= 0:
            qty = 1.0

        Line = self.env["purchase.order.line"]
        tmpl = rec.product_tmpl_id
        if tmpl:
            vals = {"order_id": self.id, "product_id": tmpl.product_variant_id.id, "product_qty": qty}
            if fmt_suffix:
                vals["name"] = f"{tmpl.name} — {fmt_suffix}"
            Line.create(vals)
        else:
            mode = {"profile": "linear", "sheet": "sheet", "fastener": "fastener"}[model]
            desc = f"{rec.display_name} — {fmt_suffix}" if fmt_suffix else rec.display_name
            Line.create({
                "order_id": self.id,
                "product_id": self._pmk_pending_product(mode).id,
                "name": desc,
                "product_qty": qty,
                "pmk_pending": True,
            })

        # Если заявка уже разбита на разделы — сразу ставим новую строку в её категорию!
        if any(l.display_type == "line_section" for l in self.order_line):
            self.action_pmk_group_by_category()
        return True

    @api.model
    def _pmk_pending_product(self, mode, create=True):
        """Служебный товар «Позиция на разнос» вида mode (шаг З-10,
        data/pending_products.xml). Удалили — заводим заново (как «Поставщик
        не выбран»): заявка с такой позицией не должна падать. create=False —
        только найти (сбор строк зовут и при чтении расчёта)."""
        name, label, uom, code, categ = PENDING_PRODUCTS[mode]
        product = self.env.ref("pmk_tech.%s" % name, raise_if_not_found=False)
        if product or not create:
            return (product or self.env["product.product"]).with_env(self.env)
        vals = {
            "name": label,
            "type": "consu",
            "is_storable": False,
            "purchase_ok": True,
            "sale_ok": False,
            "uom_id": self.env.ref(uom).id,
            "description_purchase": (
                "Позиции нет в справочнике (завели из расчёта, «на разнос»). Что "
                "заказать — в описании строки. Администратор разнесёт справочник, "
                "повторная «Заявка на металл» поставит настоящий товар."),
        }
        category = self.env.ref(categ, raise_if_not_found=False)
        if category:
            vals["categ_id"] = category.id
        tmpl = self.env["product.template"].sudo().create(vals)
        variant = tmpl.product_variant_id
        variant.default_code = code
        self.env["ir.model.data"].sudo().create({
            "module": "pmk_tech", "name": name, "model": "product.product",
            "res_id": variant.id, "noupdate": True})
        return variant.with_env(self.env)


class PurchaseOrderLineTech(models.Model):
    _inherit = "purchase.order.line"

    pmk_request_key = fields.Char(
        "Позиция технического расчёта", index=True, copy=False, readonly=True,
        help="Какая позиция технического расчёта легла в строку: товар, у "
             "листа — ещё габарит. По ней повторная «Заявка на металл» "
             "обновляет черновик.")
    pmk_request_qty = fields.Float(
        "Заявлено инженером", digits="Product Unit", copy=False, readonly=True,
        help="Количество позиции в техническом расчёте при последней «Заявке на "
             "металл». Количество строки отличается — его правил снабженец: "
             "повтор его не меняет, расхождение видно в техническом расчёте.")
    pmk_request_price = fields.Float(
        # Без digits — как у price_unit ядра (он не округляется при записи):
        # иначе сравнение «правил ли снабженец» ловило бы округление.
        "Цена заявки", copy=False, readonly=True,
        help="Цена, которую записала «Заявка на металл». Цена строки отличается "
             "— её правил снабженец (или сменил поставщика): повтор её не меняет.")
    pmk_request_name = fields.Text(
        "Описание заявки", copy=False, readonly=True,
        help="Описание, которое записала «Заявка на металл». Отличается — его "
             "правил снабженец: повтор его не меняет.")
    # Шаг З-10: позиция «на разнос» — товар служебный «Позиция на разнос»,
    # название из чертежа — в описании строки.
    pmk_pending = fields.Boolean(
        "На разнос", copy=False, readonly=True,
        help="Позиции нет в справочнике — её завели из расчёта. Что заказать — "
             "в описании строки; после разноса справочника повторная «Заявка на "
             "металл» поставит настоящий товар.")
    pmk_pending_label = fields.Char("Разнос", compute="_compute_pmk_pending_label")
    pmk_gost = fields.Char(
        "ГОСТ", compute="_compute_pmk_gost",
        help="Стандарт (ГОСТ / ТУ), вынесенный из названия позиции в отдельную колонку.")

    @api.depends("product_id", "name", "display_type")
    def _compute_pmk_gost(self):
        import re
        pat = re.compile(r"\b((?:ГОСТ(?:\s+Р)?|ТУ)\s*[\d.\-]+)", re.IGNORECASE)
        for line in self:
            if line.display_type:
                line.pmk_gost = ""
                continue
            src = (line.product_id.name or "") + " " + (line.name or "")
            m = pat.search(src)
            line.pmk_gost = m.group(1).strip() if m else ""
    pmk_format = fields.Char(
        "Формат / раскрой",
        help="Выбранный формат закупки со вкладки «Металл» (размер листа, длина хлыста, бухта, цвет).",
    )
    pmk_weight_kg = fields.Float(
        "Вес, кг",
        digits=(12, 1),
        help="Вес позиции к закупке в килограммах.",
    )

    @api.depends("pmk_pending")
    def _compute_pmk_pending_label(self):
        for line in self:
            line.pmk_pending_label = PENDING_LABEL if line.pmk_pending else False

    def _pmk_request_requested_qty(self):
        """Что заявил инженер в последний раз. Строка до доводки (ничего не
        записано) — её текущее количество."""
        self.ensure_one()
        return self.pmk_request_qty if self.pmk_request_name else self.product_qty

    def _pmk_request_edits(self):
        """Какие поля строки правил снабженец: подмножество {"qty", "price",
        "name"}. Строка до доводки — правок не различаем (пусто)."""
        self.ensure_one()
        if not self.pmk_request_name:
            return set()
        edits = set()
        if abs(self.product_qty - self.pmk_request_qty) > EPS:
            edits.add("qty")
        if abs(self.price_unit - self.pmk_request_price) >= EPS:
            edits.add("price")
        if (self.name or "") != self.pmk_request_name:
            edits.add("name")
        return edits

    def _pmk_stamp_request(self, qty=None, keep=()):
        """Запомнить, что записала заявка: текущие значения строки. qty —
        заявленное инженером, когда количество строки правил снабженец; keep —
        поля, которые правил снабженец: их записанное не трогаем, иначе его
        правка стала бы «нашей» и следующий повтор её перезаписал бы."""
        for line in self:
            vals = {"pmk_request_qty": line.product_qty if qty is None else qty}
            if "price" not in keep:
                vals["pmk_request_price"] = line.price_unit
            if "name" not in keep:
                vals["pmk_request_name"] = line.name or ""
            line.write(vals)
