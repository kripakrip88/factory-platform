# -*- coding: utf-8 -*-
"""Счёт покупателю из расчёта и его жизнь (шаги З-2 08.10 и З-9 09.10.2026).

«Счёт покупателю» — штатный заказ клиента (sale.order), по-заводски (меню и
слова — pmk_theme). Для завода КП и счёт — один документ.

ЖИЗНЬ СЧЁТА (решения Антона 09.10.2026, шаг З-9; меняют схему З-2). «Счёт
как таковой создаётся на этапе расчёта, возможно меняется или дополняется, и
только когда окончательно сформировали, прописали условия, согласовали с
руководителем» — отправляется. «Автоотправки не нужны, перенос либо руками,
либо после нажатия на кнопку «Отправить КП»».

  Черновик ── «На согласование» ──▶ На согласовании ── «Согласовано» ──▶ Согласован
     ▲                                   │ «Вернуть на доработку»            │
     └───────────────────────────────────┘                                   │
  «Отправить КП» в расчёте / сделку перенесли в «КП отправлено» руками ──▶ Отправлен
  «Выиграно» / «Оплата пришла — в работу» ──▶ В работе (оплачен);  «Проиграно» ──▶ Отменён

  • Черновик заводит кнопка «Счёт» в расчёте (metal_spec.py): один счёт на
    сделку, повтор открывает тот же. Пока счёт не отправлен, его изделия идут
    вслед за расчётом сами — правка и сохранение расчёта пересобирают строки
    изделий черновика (без редакций); строки-услуги не трогаются.
  • Технически состояния — штатные draft / sent / sale / cancel (на них
    опираются ядро, планировщик, технический расчёт pmk_tech), согласование —
    своё поле pmk_approval. Состояние словами для людей — pmk_status.
  • Согласование — наблюдение, а не запрет: отправить можно и без отметки,
    тогда на счёте и в окне «Отправить КП» видно «не согласован». Правка
    согласованного счёта (или его расчёта) возвращает его в «Черновик».
  • Отправленный — зафиксирован: расчёт поменяли — на счёте плашка «расчёт
    изменился после отправки», при следующей «Отправить КП» — новая РЕДАКЦИЯ
    того же счёта («ред. 2»), прежняя хранится только для чтения. Условия,
    услуги и дата отправленного в форме закрыты (снимок обязан хранить то,
    что видел клиент); поменять их — кнопка «Новая редакция»: снимок, счёт
    снова черновик «ред. N+1», дальше обычный путь.
  • Задачи «Согласовать» / «Доработать» закрываются сами, когда больше не
    ждут: передан на согласование, отправлен, в работе, отменён.

СТРОКИ. Изделия расчёта — служебный товар-услуга «Изготовление
металлоконструкций» (data/product.xml), описание = название изделия,
количество, «шт», цена клиенту за штуку; строка помнит своё изделие
(pmk_spec_product_id) и что она из расчёта (pmk_from_spec). Такие строки в
счёте только для чтения — «две правды» (цена в счёте ≠ цене в расчёте) не
бывает: меняют в расчёте (sale_order_line.py держит это и на сервере).
Доставка, монтаж и прочее, чего в расчёте нет, — «Добавить услугу»: строка
свободным текстом с ценой (товар «Услуга»), правится и удаляется в счёте,
новая редакция её переносит как есть. Налог — режим организации на дату
счёта (pmk_org); компания — «цены включают налог»: сумма счёта = сумме КП.

РЕДАКЦИИ (шаг З-2). Действующий счёт остаётся той же записью (тот же номер,
ссылки из сделки, планировщика и ленты живы), счётчик pmk_revision растёт.
Прежняя редакция — СНИМОК: отдельный sale.order с тем же номером, собранный
явными значениями (price_unit и tax_ids — вычисляемые поля, copy() их не
переносит), отменён, заблокирован, без сделки (не попадает в счётчики
sale_crm и на схему «Связи»), со ссылкой на действующий. Снимок только для
чтения. Свои операции идут суперпользователем (sudo) с флагом контекста:
флаг без sudo не действует — контекст RPC-запроса задаёт браузер.

«ПОДТВЕРДИТЬ» = «ВЫИГРАНО». Кнопка подписана «Оплата пришла — в работу»:
подтверждение счёта переводит сделку в «Выиграно» (там появляется строка
планировщика). Писем не шлём: action_confirm без send_email, задачи
согласования — без письма о назначении (mail_activity_quick_update).
"""
import logging

from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare, html2plaintext
from odoo.tools.misc import clean_context
from .work_days import parse_lead_info

_logger = logging.getLogger(__name__)

# Контекст: свои операции со снимками (создание, отмена, блокировка).
FREEZE = "pmk_revision_freeze"
# Контекст: не запускать связку сделка ↔ счёт ↔ планировщик (crm_lead.py).
SKIP = "pmk_orders_skip"
# Контекст (шаг З-9): свои операции со строками-изделиями (пересборка из
# расчёта, редакция). Как и FREEZE — только вместе с sudo.
SYNC = "pmk_spec_lines_sync"
# Контекст (шаг З-9): запись не сбрасывает «Согласован» (свои служебные записи).
KEEP_APPROVAL = "pmk_approval_keep"
# Контекст (шаг З-9): новая строка в счёте — «Добавить услугу».
ADD_SERVICE = "pmk_add_service"

APPROVER_GROUP = "pmk_orders.group_invoice_approver"
ACT_APPROVE = "pmk_orders.mail_activity_type_invoice_approve"
ACT_REWORK = "pmk_orders.mail_activity_type_invoice_rework"

APPROVAL = [
    ("none", "Не согласовывался"),
    ("pending", "На согласовании"),
    ("approved", "Согласован"),
]
# Согласование убрано (Антон 25.10.2026: «убираем согласование») — в статусе
# его шагов нет; поле pmk_approval и методы остались для старых счетов.
STATUS = [
    ("draft", "Черновик"),
    ("sent", "Отправлен"),
    ("postpay", "Постоплата"),
    ("sale", "В работе (оплачен)"),
    ("cancel", "Отменён"),
]
LEAD_FROM = [
    ("payment", "с момента оплаты"),
    ("drawings", "с момента согласования чертежей"),
    ("invoice", "с даты счёта"),
]
DELIVERY = [
    ("pickup", "Самовывоз"),
    ("delivery", "Доставка"),
]
# Условия счёта (шаг З-9): правятся в счёте, переносятся в новую редакцию
# (это та же запись) и хранятся в снимке.
TERMS_FIELDS = ("pmk_payment_note", "pmk_lead_days", "pmk_lead_from",
                "pmk_delivery", "pmk_delivery_address", "pmk_payment_cond_id", "pmk_delivery_cond_id", "pmk_weight_price_unit")
# Правка этих полей у согласованного черновика возвращает его в «Черновик».
APPROVAL_RESET_FIELDS = frozenset({
    "order_line", "partner_id", "pmk_org_id", "payment_term_id", "note", "pmk_spec_id",
    *TERMS_FIELDS,
})

# Поля снимка, которые меняют содержание того, что ушло клиенту (и что
# печатается: ссылка клиента, дата поставки, инкотермс sale_stock — их
# имена держим и без модуля, лишнее имя ничего не ломает). Лента, вложения, ссылка
# портала, активности не здесь: открытие и печать снимка пишут их сами.
# Менеджер, команда, теги в форме снимка закрыты видом (readonly), сервер
# их не держит: это не содержание счёта.
SNAPSHOT_LOCKED_FIELDS = frozenset({
    "name", "order_line", "partner_id", "partner_invoice_id", "partner_shipping_id",
    "pmk_org_id", "state", "date_order", "validity_date", "pricelist_id",
    "fiscal_position_id", "note", "payment_term_id", "client_order_ref",
    "commitment_date", "incoterm", "incoterm_location",
    "pmk_spec_id", "opportunity_id",
    "pmk_revision", "pmk_is_revision", "pmk_revision_of_id", "locked", "company_id",
    "currency_id",
    # Шаг З-9: условия, согласование, дата отправки.
    "pmk_approval", "pmk_sent_date", *TERMS_FIELDS,
})


def freeze_allowed(env):
    """Свои операции со снимком: sudo И флаг вместе (флаг один — от клиента)."""
    return bool(env.su and env.context.get(FREEZE))


def spec_lines_allowed(env):
    """Свои операции со строками-изделиями: sudo И флаг (пересборка, редакция,
    снимок)."""
    return bool(env.su and (env.context.get(SYNC) or env.context.get(FREEZE)))


def ru_env(records):
    """Записи с языком: события ленты (смена состояния, «Создано: …») пишутся
    словами языка окружения. Из браузера язык есть, из odoo shell и cron —
    нет, и в ленту легли бы «Quotation Sent → Sales Order»."""
    if records.env.context.get("lang"):
        return records
    return records.with_context(lang="ru_RU")


def money_text(env, amount, currency):
    """«9 500 000,00 ₽» — неразрывные пробелы, как в карточках сделки."""
    lang = env["res.lang"]._lang_get(env.lang or "ru_RU") or env["res.lang"]._lang_get("ru_RU")
    if lang:
        text = lang.format("%.2f", amount or 0.0, grouping=True)
    else:
        text = "%.2f" % (amount or 0.0)
    symbol = currency.symbol or ""
    return ("%s %s" % (text, symbol)).strip().replace(" ", " ")


def snapshot_error(order):
    return UserError(_(
        "%(name)s — прежняя редакция счёта, только для чтения: по ней видно, что и по "
        "какой цене уходило клиенту. Действующая редакция — %(current)s.",
        name=order.display_name,
        current=order.pmk_revision_of_id.display_name or _("не найдена")))


class SaleOrder(models.Model):
    _inherit = "sale.order"

    # «Продавец» → «Менеджер» (Антон 14.10.2026): в счетах МоегоСклада это
    # «Владелец-сотрудник» — кто завёл документ (pmk_moysklad.sync_owners).
    user_id = fields.Many2one(string="Менеджер")
    # «Клиент» → «Контрагент» по всей системе (Антон 14.10.2026).
    partner_id = fields.Many2one(string="Контрагент")

    # Шапка счёта (14.10.2026): вес продукции — из расчёта Odoo (основание —
    # ссылкой на расчёт); ИНН организации и контрагента — серым рядом с подписью.
    pmk_weight_text = fields.Char("Вес продукции", compute="_compute_pmk_weight_text")
    pmk_metal_cost_text = fields.Char("Металл к закупке", compute="_compute_pmk_kpi_texts")
    pmk_margin_text = fields.Char("Маржа над металлом", compute="_compute_pmk_kpi_texts")
    pmk_client_price_text = fields.Char("Цена клиенту", compute="_compute_pmk_kpi_texts")
    pmk_partner_vat = fields.Char("ИНН контрагента", related="partner_id.vat")
    pmk_org_inn = fields.Char("ИНН организации", related="pmk_org_id.inn")

    @api.depends("pmk_spec_id.total_weight")
    def _compute_pmk_weight_text(self):
        for order in self:
            kg = order.pmk_spec_id.total_weight
            if not kg:
                order.pmk_weight_text = False
            elif kg >= 1000:
                order.pmk_weight_text = ("%.3f т" % (kg / 1000)).replace(".", ",")
            else:
                order.pmk_weight_text = ("%.1f кг" % kg).replace(".", ",")

    @api.depends("pmk_spec_id", "amount_total")
    def _compute_pmk_kpi_texts(self):
        def _fmt_rub(val):
            return "%s ₽" % ("{:,.0f}".format(round(val)).replace(",", " "))

        for order in self:
            spec = order.pmk_spec_id
            if not spec:
                order.pmk_metal_cost_text = False
                order.pmk_margin_text = False
                order.pmk_client_price_text = _fmt_rub(order.amount_total) if order.amount_total else False
                continue
            cost = float((spec["total_cost_fact"] if "total_cost_fact" in spec._fields else 0.0) or 0.0)
            price = float((spec["price_customer_total"] if "price_customer_total" in spec._fields else 0.0) or 0.0)
            if not price and order.amount_total:
                price = float(order.amount_total)
            margin_amt = float((spec["margin_amount"] if "margin_amount" in spec._fields else 0.0) or 0.0)
            margin_pct = float((spec["margin_pct"] if "margin_pct" in spec._fields else 0.0) or 0.0)
            order.pmk_metal_cost_text = _fmt_rub(cost) if cost else "—"
            if margin_amt or margin_pct:
                order.pmk_margin_text = "%s (%s%%)" % (_fmt_rub(margin_amt), ("%.1f" % margin_pct).replace(".", ","))
            else:
                order.pmk_margin_text = "—"
            order.pmk_client_price_text = _fmt_rub(price) if price else "—"

    pmk_spec_id = fields.Many2one(
        "pmk.metal.spec", "Расчёт", index=True, ondelete="set null", copy=False,
        tracking=True,
        help="Расчёт, из которого выставлен счёт: его изделия — строки счёта.")
    pmk_revision = fields.Integer(
        "Редакция", default=1, copy=False, readonly=True,
        help="Номер редакции: расчёт поменяли после отправки и снова отправили КП — "
             "редакция растёт, номер счёта тот же.")
    pmk_is_revision = fields.Boolean(
        "Прежняя редакция", index=True, copy=False, readonly=True,
        help="Снимок того, что уходило клиенту до следующей редакции. Только для чтения.")
    pmk_revision_of_id = fields.Many2one(
        "sale.order", "Действующая редакция", index=True, ondelete="set null",
        copy=False, readonly=True)
    pmk_revision_ids = fields.One2many(
        "sale.order", "pmk_revision_of_id", "Прежние редакции", readonly=True)
    pmk_revision_label = fields.Char("Ред.", compute="_compute_pmk_revision_label")
    pmk_deal_number = fields.Char(
        related="opportunity_id.pmk_number", string="Номер сделки")
    pmk_task_ids = fields.One2many("project.task", "pmk_sale_order_id", "Заказы в работе")
    pmk_task_count = fields.Integer("Заказ", compute="_compute_pmk_task_count")

    # ─── Шаг З-9: согласование и состояние словами ──────────────────────
    pmk_approval = fields.Selection(
        APPROVAL, "Согласование", default="none", required=True, copy=False,
        tracking=True,
        help="Руководитель смотрит счёт до отправки. Ничего не запрещает: отправить "
             "можно и без отметки — тогда на счёте видно «не согласован».")
    pmk_status = fields.Selection(
        STATUS, "Статус", compute="_compute_pmk_status", inverse="_inverse_pmk_status",
        store=True, index=True)
    pmk_sent_date = fields.Datetime(
        "Отправлен", copy=False, readonly=True,
        help="Когда счёт последний раз отмечен отправленным клиенту.")
    pmk_is_approver = fields.Boolean(compute="_compute_pmk_is_approver")

    # ─── Шаг З-9: условия ───────────────────────────────────────────────
    # Хранятся в счёте и печатаются (шаблон КП/счёта — шаг 62: готовые
    # строки pmk_lead_text и pmk_delivery_text).
    pmk_payment_note = fields.Char(
        "Оплата", tracking=True,
        help="Как платят, своими словами: «100% предоплата», «50% предоплата, 50% перед "
             "отгрузкой». Срок оплаты из списка — строкой выше.")
    pmk_lead_days = fields.Integer(
        "Срок изготовления, раб. дней", tracking=True,
        help="Рабочих дней на изготовление. 0 — срок не указан.")
    pmk_lead_from = fields.Selection(
        LEAD_FROM, "Срок считается", default="payment", tracking=True)
    pmk_lead_text = fields.Char(
        "Срок изготовления", compute="_compute_pmk_lead_text", inverse="_inverse_pmk_lead_text",
        help="Для печати: «20 раб. дней с момента оплаты».")
    pmk_payment_cond_id = fields.Many2one(
        "pmk.payment.condition", "Условия оплаты",
        help="Выберите условие оплаты из справочника или впишите новое — оно сохранится в список.",
    )
    pmk_delivery_cond_id = fields.Many2one(
        "pmk.delivery.condition", "Условия доставки",
        help="Выберите условие доставки из справочника или впишите новое — оно сохранится в список.",
    )
    pmk_weight_price_unit = fields.Selection(
        [("ton", "₽/т"), ("kg", "₽/кг")],
        string="Цена за вес", default="ton",
        help="Переключатель отображения столбца цены за вес во вкладке «Изделия»: за тонну или за килограмм.",
    )
    pmk_delivery = fields.Selection(
        DELIVERY, "Доставка", tracking=True,
        help="Самовывоз со склада завода или доставка по адресу.")
    pmk_delivery_address = fields.Char(
        "Адрес доставки", tracking=True,
        help="Подставляется адрес доставки клиента — поправьте, если везём на объект.")
    pmk_delivery_text = fields.Char(
        "Доставка (для печати)", compute="_compute_pmk_delivery_text")

    # ─── Шаг З-9: сигналы и подписи (не хранятся) ───────────────────────
    pmk_tax_text = fields.Char(
        "Налог", compute="_compute_pmk_tax_text",
        help="Строка налога под итогом — как в КП: по режиму организации на дату счёта.")
    pmk_spec_changed_text = fields.Char(compute="_compute_pmk_spec_texts")
    pmk_skip_text = fields.Char(compute="_compute_pmk_spec_texts")
    pmk_lines_hint = fields.Char(compute="_compute_pmk_spec_texts")
    pmk_approval_signal = fields.Char(compute="_compute_pmk_approval_signal")

    @api.depends("pmk_revision", "pmk_is_revision")
    def _compute_pmk_revision_label(self):
        for order in self:
            revision = order.pmk_revision or 1
            order.pmk_revision_label = (
                "ред. %s" % revision if order.pmk_is_revision or revision > 1 else False)

    @api.depends("pmk_revision", "pmk_is_revision")
    def _compute_display_name(self):
        """«СЧ-00001 ред. 2» — номер целиком, редакция сразу за ним (и перед
        клиентом, если ядро его дописывает: sale_show_partner_name)."""
        super()._compute_display_name()
        for order in self:
            label, name, shown = order.pmk_revision_label, order.name, order.display_name
            if label and name and shown and shown.startswith(name):
                order.display_name = "%s %s%s" % (name, label, shown[len(name):])

    @api.depends("pmk_task_ids")
    def _compute_pmk_task_count(self):
        Task = self.env["project.task"]
        if not Task.has_access("read"):
            self.pmk_task_count = 0
            return
        data = Task._read_group(
            [("pmk_sale_order_id", "in", self.ids)], ["pmk_sale_order_id"], ["__count"])
        counts = {order.id: count for order, count in data}
        for order in self:
            order.pmk_task_count = counts.get(order.id, 0)

    @api.depends("state", "pmk_approval", "pmk_postpay")
    def _compute_pmk_status(self):
        for order in self:
            if order.state == "sale" and order.pmk_postpay:
                order.pmk_status = "postpay"
            else:
                order.pmk_status = order.state or "draft"

    def _inverse_pmk_status(self):
        for order in self:
            if order.pmk_is_revision:
                continue
            target = order.pmk_status
            if target == "postpay":
                if not order.pmk_postpay or order.state != "sale":
                    order.action_pmk_postpay_start()
            elif target == "sale":
                if order.pmk_postpay:
                    order.pmk_postpay = False
                if order.state in ("draft", "sent"):
                    order.action_confirm()
            elif target == "sent":
                if order.state == "draft":
                    order.action_quotation_sent()
            elif target == "draft":
                if order.state == "cancel":
                    order.action_draft()

    @api.depends_context("uid")
    def _compute_pmk_is_approver(self):
        value = self.env.user.has_group(APPROVER_GROUP)
        for order in self:
            order.pmk_is_approver = value

    @api.depends("pmk_lead_days", "pmk_lead_from")
    def _compute_pmk_lead_text(self):
        labels = dict(LEAD_FROM)
        for order in self:
            if order.pmk_lead_days > 0:
                order.pmk_lead_text = ("%s раб. %s %s" % (
                    order.pmk_lead_days, _plural_days(order.pmk_lead_days),
                    labels.get(order.pmk_lead_from) or "")).strip()
            else:
                order.pmk_lead_text = False

    def _inverse_pmk_lead_text(self):
        for order in self:
            if order.pmk_is_revision or order.pmk_lead_days:
                continue
            days, lead_from = parse_lead_info(order.pmk_lead_text or "")
            if days > 0:
                order.pmk_lead_days = days
                if lead_from and not order.pmk_lead_from:
                    order.pmk_lead_from = lead_from

    @api.model
    def _pmk_extract_lead_from_sources(self, note=None, payment_note=None):
        """Извлечь (days, lead_from) из примечаний / условий счёта."""
        sources = []
        if note:
            sources.append(html2plaintext(note))
        if payment_note:
            sources.append(str(payment_note))
        for src in sources:
            days, lead_from = parse_lead_info(src)
            if days > 0:
                return days, lead_from or "payment"
        return 0, None

    @api.onchange("note", "pmk_payment_note")
    def _onchange_pmk_extract_lead(self):
        for order in self:
            if order.pmk_lead_days:
                continue
            days, lead_from = self._pmk_extract_lead_from_sources(
                note=order.note, payment_note=order.pmk_payment_note
            )
            if days > 0:
                order.pmk_lead_days = days
                if lead_from:
                    order.pmk_lead_from = lead_from

    @api.onchange("pmk_payment_cond_id")
    def _onchange_pmk_payment_cond_id(self):
        for order in self:
            if order.pmk_payment_cond_id:
                order.pmk_payment_note = order.pmk_payment_cond_id.name

    @api.onchange("pmk_delivery_cond_id")
    def _onchange_pmk_delivery_cond_id(self):
        for order in self:
            if order.pmk_delivery_cond_id:
                txt = (order.pmk_delivery_cond_id.name or "").strip()
                if "самовывоз" in txt.lower():
                    order.pmk_delivery = "pickup"
                else:
                    order.pmk_delivery = "delivery"

    @api.depends("pmk_delivery", "pmk_delivery_address", "pmk_delivery_cond_id")
    def _compute_pmk_delivery_text(self):
        for order in self:
            if order.pmk_delivery_cond_id:
                base = (order.pmk_delivery_cond_id.name or "").strip()
                addr = (order.pmk_delivery_address or "").strip()
                order.pmk_delivery_text = ("%s (%s)" % (base, addr)) if (addr and addr.lower() not in base.lower()) else base
                continue
            if order.pmk_delivery == "pickup":
                order.pmk_delivery_text = "Самовывоз"
            elif order.pmk_delivery == "delivery":
                address = (order.pmk_delivery_address or "").strip()
                order.pmk_delivery_text = "Доставка: %s" % address if address else "Доставка"
            else:
                order.pmk_delivery_text = False

    # «Самовывоз» отдельно не выбирается (Антон 14.10.2026): адрес в «Условиях
    # доставки» есть — доставка, пусто — самовывоз (печать — «Самовывоз»).
    @api.onchange("pmk_delivery_address")
    def _onchange_pmk_delivery_address(self):
        for order in self:
            order.pmk_delivery = "delivery" if (order.pmk_delivery_address or "").strip() else "pickup"

    @api.onchange("pmk_delivery")
    def _onchange_pmk_delivery(self):
        """Доставка — адрес доставки клиента одной строкой, если пусто."""
        for order in self:
            if order.pmk_delivery == "delivery" and not order.pmk_delivery_address:
                partner = order.partner_shipping_id or order.partner_id
                address = partner._display_address(without_company=True) if partner else ""
                order.pmk_delivery_address = ", ".join(
                    part.strip() for part in (address or "").splitlines() if part.strip()) or False

    @api.depends("amount_tax", "amount_total", "currency_id", "pmk_org_id", "date_order",
                 "company_id")
    def _compute_pmk_tax_text(self):
        for order in self:
            label, amount = order._pmk_tax_line()
            if amount is None:
                order.pmk_tax_text = label
            else:
                order.pmk_tax_text = "%s %s" % (
                    label, money_text(order.env, amount, order.currency_id))

    def _pmk_tax_line(self):
        """(подпись, сумма или None) — та же подпись, что в печати КП
        (pmk_bridge/tools/seller.tax_line по режиму организации на дату), сумма —
        фактический налог счёта (у услуг налог тот же, режим один на счёт)."""
        self.ensure_one()
        org = self.pmk_org_id
        if org:
            day = fields.Date.to_date(self.date_order) if self.date_order else fields.Date.context_today(self)
            label, printed = org._pmk_tax_line(day, self.amount_total, self.company_id)
            return label, (None if printed is None else self.amount_tax)
        currency = self.currency_id or self.company_id.currency_id or self.env.company.currency_id
        if currency.is_zero(self.amount_tax):
            return "Без НДС", None
        return "в том числе налог:", self.amount_tax

    @api.depends("state", "pmk_is_revision", "pmk_spec_id", "partner_id", "pmk_org_id",
                 "order_line.name", "order_line.product_uom_qty", "order_line.price_unit",
                 "order_line.pmk_from_spec", "pmk_revision")
    def _compute_pmk_spec_texts(self):
        for order in self:
            order.pmk_spec_changed_text = False
            order.pmk_skip_text = False
            order.pmk_lines_hint = False
            if order.pmk_is_revision or not order._origin.id:
                continue
            spec = order.pmk_spec_id.sudo()
            if order.state == "draft" and not spec:
                # Счёт без расчёта (типовое изделие, 20.10.2026): строки — руками.
                order.pmk_lines_hint = _(
                    "Изделия заведены руками. Посчитать по металлу — «Создать → Расчёт»: "
                    "строки уйдут в расчёт, и счёт пойдёт за ним.")
            elif order.state == "draft":
                order.pmk_lines_hint = _(
                    "Изделия идут вслед за расчётом: поправьте их в расчёте — черновик "
                    "обновится сам. Доставка, монтаж — «Добавить услугу».")
            elif order.state == "sent":
                order.pmk_lines_hint = _(
                    "Счёт отправлен: изделия, услуги и условия закрыты — так их видел клиент. "
                    "Изменить — «Новая редакция» (прежняя сохранится, счёт снова станет "
                    "черновиком) или поправьте расчёт и нажмите «Отправить КП» — уйдёт ред. %s.",
                    (order.pmk_revision or 1) + 1)
            if not spec:
                continue
            if order.state == "draft":
                # Все позиции расчёта теперь видны прямо в таблице с цветной точкой-индикатором,
                # поэтому дублирующая жёлтая плашка сверху не нужна.
                continue
            if order.state not in ("sent", "sale"):
                continue
            deal = order.opportunity_id.sudo()
            partner = self._pmk_invoice_partner(deal, spec)
            org = spec.pmk_org_id or deal.pmk_org_id
            if self._pmk_spec_signature(spec, partner, org) == order._origin._pmk_signature():
                continue
            if order.state == "sale":
                order.pmk_spec_changed_text = _(
                    "Расчёт %s изменился после отправки — счёт в работе, в него изменения не "
                    "попадут.", spec.name)
            else:
                order.pmk_spec_changed_text = _(
                    "Расчёт %(spec)s изменился после отправки: в счёт войдёт ред. %(next)s при "
                    "«Отправить КП».", spec=spec.name, next=(order.pmk_revision or 1) + 1)

    @api.depends("state", "pmk_approval", "pmk_is_revision")
    def _compute_pmk_approval_signal(self):
        for order in self:
            if (not order.pmk_is_revision and order.state in ("sent", "sale")
                    and order.pmk_approval != "approved"):
                order.pmk_approval_signal = _("Отправлен без согласования")
            else:
                order.pmk_approval_signal = False

    # ─── Запись: снимок только для чтения, согласование, отправка ───────
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("pmk_lead_days") and (vals.get("note") or vals.get("pmk_payment_note")):
                days, lead_from = self._pmk_extract_lead_from_sources(
                    note=vals.get("note"), payment_note=vals.get("pmk_payment_note")
                )
                if days > 0:
                    vals["pmk_lead_days"] = days
                    if "pmk_lead_from" not in vals and lead_from:
                        vals["pmk_lead_from"] = lead_from
        return super().create(vals_list)

    def write(self, vals):
        if not freeze_allowed(self.env) and SNAPSHOT_LOCKED_FIELDS & set(vals):
            for order in self:
                if order.pmk_is_revision:
                    raise snapshot_error(order)
        if vals.get("state") == "sent" and "pmk_sent_date" not in vals:
            vals = dict(vals, pmk_sent_date=fields.Datetime.now())
        reset = self.browse()
        if (not self.env.context.get(KEEP_APPROVAL) and "pmk_approval" not in vals
                and APPROVAL_RESET_FIELDS & set(vals)):
            reset = self.filtered(lambda o: o.state == "draft" and o.pmk_approval == "approved"
                                  and not o.pmk_is_revision)
        newly_sent = closing = self.browse()
        if vals.get("state") == "sent":
            newly_sent = self.filtered(lambda o: o.state != "sent" and not o.pmk_is_revision)
        elif vals.get("state") in ("sale", "cancel"):
            # В работу или отменён — в т. ч. прямо из черновика («Выиграно»,
            # «Оплата пришла», «Отмена»), мимо «Отправлен».
            closing = self.filtered(lambda o: o.state != vals["state"] and not o.pmk_is_revision)
        res = super().write(vals)
        if not self.env.context.get(SYNC) and ({"pmk_org_id", "partner_id"} & set(vals)):
            for order in self:
                if order.pmk_spec_id and not order.pmk_is_revision and order.state in ("draft", "sent"):
                    spec_vals = {}
                    if "pmk_org_id" in vals and order.pmk_spec_id.pmk_org_id != order.pmk_org_id:
                        spec_vals["pmk_org_id"] = order.pmk_org_id.id or False
                    if "partner_id" in vals and order.pmk_spec_id.partner_id != order.partner_id:
                        spec_vals["partner_id"] = order.partner_id.id or False
                    if spec_vals:
                        order.pmk_spec_id.sudo().with_context(pmk_orders_spec_writing=True).write(spec_vals)
        if reset:
            reset._pmk_reset_approval(_(
                "Счёт изменён после согласования — снова «Черновик»: согласуйте заново."))
        if newly_sent:
            newly_sent._pmk_after_sent()
        if closing:
            closing._pmk_close_approval(vals["state"])
        # Автоизвлечение срока из примечаний/условий, если pmk_lead_days ещё 0
        if "pmk_lead_days" not in vals and ("note" in vals or "pmk_payment_note" in vals):
            for order in self:
                if order.pmk_is_revision or order.pmk_lead_days:
                    continue
                days, lead_from = self._pmk_extract_lead_from_sources(
                    note=order.note, payment_note=order.pmk_payment_note
                )
                if days > 0:
                    upd = {"pmk_lead_days": days}
                    if lead_from and "pmk_lead_from" not in vals:
                        upd["pmk_lead_from"] = lead_from
                    super(SaleOrder, order.sudo().with_context(**{KEEP_APPROVAL: True})).write(upd)
        # Если изменился срок изготовления — пересчитать крайнюю дату на незафиксированных задачах
        if ("pmk_lead_days" in vals or "pmk_lead_from" in vals) and not self.env.context.get(SKIP):
            for order in self.filtered(lambda o: not o.pmk_is_revision and o.pmk_lead_days > 0):
                tasks = order._pmk_planner_rows().filtered(
                    lambda r: r.active and not r.pmk_date_due_manual
                )
                for task in tasks:
                    plan = task._pmk_plan_dates(order, row=task)
                    if plan["due"] and (plan["start"], plan["due"]) != (task.pmk_date_start, task.pmk_date_due):
                        task._pmk_write_plan(plan)
        return res

    def create_document_from_attachment(self, attachment_ids):
        """Счёт из файла (PDF/XML вставкой Ctrl+V или перетаскиванием в
        список и канбан счетов — зона ядра рисуется и без «Новое») — нет:
        счёт рождается кнопкой «Счёт» в расчёте (шаг З-9). Иначе появлялся бы
        черновик без сделки и расчёта, клиентом — сам пользователь.
        Вернуть — убрать метод (docs/disabled-features.md, шаг З-9)."""
        raise UserError(_(
            "Счёт покупателю из файла не заводится: черновик — кнопкой «Счёт» в расчёте "
            "сделки. Файл клиента приложите к сделке или к расчёту."))

    def _pmk_reset_approval(self, text):
        for order in self:
            if order.pmk_approval == "none":
                continue
            order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "none"})
            order._pmk_note(text)

    def _pmk_after_sent(self):
        """Счёт ушёл клиенту: несогласованная задача «Согласовать» больше не
        ждёт — закрыта с отзывом; «На согласовании» → без отметки (пометка
        «Отправлен без согласования» видна на счёте). Задача «Доработать
        счёт» — тоже закрыта: доработанный ушёл."""
        for order in self:
            if order.pmk_approval == "pending":
                order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "none"})
            order.sudo().activity_feedback(
                [ACT_APPROVE], feedback=_("Счёт отправлен клиенту без отметки «Согласовано»."))
            order.sudo().activity_feedback(
                [ACT_REWORK], feedback=_("Счёт отправлен клиенту."))

    def _pmk_close_approval(self, state):
        """Счёт в работе или отменён: задачи «Согласовать» и «Доработать»
        больше не ждут — закрыты с отзывом; «На согласовании» → без отметки
        (у счёта в работе видно «Отправлен без согласования»)."""
        text = (_("Счёт в работу — согласование больше не ждёт.") if state == "sale"
                else _("Счёт отменён — согласование больше не ждёт."))
        for order in self:
            if order.pmk_approval == "pending":
                order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "none"})
            order.sudo().activity_feedback([ACT_APPROVE, ACT_REWORK], feedback=text)

    def _pmk_note(self, text):
        """Заметка в ленту счёта — без уведомлений подписчикам."""
        body = text if isinstance(text, Markup) else escape(text)
        for order in self:
            order.sudo()._message_log(body=body)

    @api.ondelete(at_uninstall=False)
    def _pmk_unlink_except_revision(self):
        if freeze_allowed(self.env):
            return
        for order in self:
            if order.pmk_is_revision:
                raise snapshot_error(order)

    def action_confirm(self):
        for order in self:
            if order.pmk_is_revision:
                raise snapshot_error(order)
        res = super(SaleOrder, ru_env(self)).action_confirm()
        if not self.env.context.get(SKIP):
            self.filtered(lambda o: o.state == "sale")._pmk_after_confirm()
        return res

    def _pmk_after_confirm(self):
        """«Оплата пришла — в работу» = «Выиграно» на сделке.

        Сделка в работе и её можно менять — переводим в выигранные (там
        появится строка планировщика, crm_lead.py). Сделки нет, она уже
        выиграна или менять её нельзя — строка планировщика сразу. Права —
        того, кто подтвердил: чужую сделку не двигаем, как и отправка КП
        (pmk_deal/models/kp_sent.py).
        """
        for order in self:
            deal = order.opportunity_id
            if (deal and deal.active and deal.won_status == "pending"
                    and not deal.stage_id.is_won and deal.has_access("write")):
                deal.action_set_won()
                if order._pmk_planner_rows():
                    continue
            order._pmk_ensure_planner_row()
        for order in self:
            order._pmk_sync_tasks_after_payment()

    # ─── Строка планировщика ────────────────────────────────────────────
    def _pmk_planner_rows(self):
        """Строки «Заказов в работе» этого счёта или его сделки (и архивные)."""
        self.ensure_one()
        domain = [("pmk_sale_order_id", "=", self.id)]
        if self.opportunity_id:
            domain = ["|", ("pmk_deal_id", "=", self.opportunity_id.id)] + domain
        return self.env["project.task"].sudo().with_context(active_test=False).search(domain)

    def _pmk_ensure_planner_row(self):
        """Ровно одна строка на действующий счёт: есть (даже в архиве) —
        только связываем со счётом, нет — заводим в «Очереди»."""
        Task = self.env["project.task"]
        rows = Task.browse()
        for order in self:
            if order.pmk_is_revision:
                continue
            found = order._pmk_planner_rows()
            if found:
                missing = found.filtered(lambda row: not row.pmk_sale_order_id)
                if missing:
                    missing.write({"pmk_sale_order_id": order.id})
                # Шаг З-15: сдача пуста и руками не правилась — от срока счёта.
                found.filtered(lambda row: row.pmk_sale_order_id == order)._pmk_fill_plan_dates()
                rows |= found
                continue
            rows |= Task._pmk_create_order_row(deal=order.opportunity_id, order=order)
        return rows

    def _pmk_sync_tasks_after_payment(self, paid_day=None):
        """Проставить дату оплаты и пересчитать крайнюю дату на связанных задачах."""
        today = fields.Date.context_today(self)
        for order in self:
            if order.pmk_is_revision:
                continue
            rows = order._pmk_planner_rows().filtered("active")
            if not rows:
                continue
            paid_amount = float(getattr(order, "pmk_bank_paid", 0.0) or 0.0)
            pay_status = getattr(order, "pmk_pay_status", "unpaid")
            eff_day = paid_day or getattr(order, "pmk_ms_paid_on", False) or today
            for row in rows:
                upd = {}
                if paid_amount > 0 and float(row.pmk_paid_amount or 0.0) < paid_amount:
                    upd["pmk_paid_amount"] = paid_amount
                if (paid_amount > 0 or pay_status in ("paid", "partial")) and not row.pmk_paid_date:
                    upd["pmk_paid_date"] = eff_day
                if upd:
                    row.sudo().write(upd)
                if not row.pmk_date_due_manual and order.pmk_lead_days > 0:
                    plan = row._pmk_plan_dates(order, row=row)
                    if plan["due"] and (plan["start"], plan["due"]) != (row.pmk_date_start, row.pmk_date_due):
                        row._pmk_write_plan(plan)

    # ─── Кнопки ─────────────────────────────────────────────────────────
    def action_open_planner_row(self):
        """Кнопка «Заказ»: строки нет — форма новой с данными счёта, одна —
        она сама, несколько — список."""
        self.ensure_one()
        rows = self.env["project.task"].search([("pmk_sale_order_id", "=", self.id)])
        action = self.env["project.task"]._pmk_rows_action(rows)
        if not rows:
            action["context"] = self.env["project.task"]._pmk_row_defaults(
                deal=self.opportunity_id, order=self)
        return action

    # ─── Меню «Создать ▾» / «Печать ▾» счёта (как в сделке, 20.10.2026) ──
    def pmk_doc_menu(self):
        """Пункты меню документов счёта (виджет pmk_deal_doc_menu). Антон:
        «кнопка Создать, так же как в сделке»."""
        menu = {
            "create": [
                {"key": "spec", "label": _("Расчёт"), "icon": "fa-calculator",
                 "method": "action_pmk_doc_spec"},
                {"key": "task", "label": _("Задача"), "icon": "fa-check-square-o",
                 "method": "action_pmk_doc_task"},
                # Шапка «вариант А» (25.10.2026): счётчик «Заказ» с нулём скрыт —
                # завести строку плана отсюда (есть — откроется она).
                {"key": "order", "label": _("Заказ (в план)"), "icon": "fa-industry",
                 "method": "action_open_planner_row"},
            ],
            "print": [],
            # «Печать и отправка» (Антон 25.10.2026): «Отправить КП» — не кнопкой
            # шапки, а пунктом меню печати, под чертой.
            "send": [],
        }
        order = self[:1]
        if order and order.pmk_spec_id and not order.pmk_is_revision and order.state in ("draft", "sent"):
            menu["send"].append({"key": "send_kp", "label": _("Отправить КП клиенту"), "icon": "fa-envelope-o",
                                 "method": "action_pmk_send_kp"})
        if self[:1] and self.env.ref("l10n_ru_doc.action_report_saleorder_new", raise_if_not_found=False):
            menu["print"].append({"key": "invoice", "label": _("Счёт (PDF)"), "icon": "fa-file-pdf-o",
                                  "method": "action_pmk_doc_print_invoice"})
        if self[:1].pmk_spec_id:
            menu["print"].append({"key": "kp", "label": _("КП (PDF)"), "icon": "fa-file-pdf-o",
                                  "method": "action_pmk_doc_print_kp"})
        return menu

    def pmk_picker_menu(self):
        """Пункты меню «+» / «Справочник» под строками счёта (2026-12-13).
        Каждый модуль калькулятора (pmk_bolt, pmk_zakladnye, pmk_kolodec, доборка…)
        дописывает свой пункт сюда через super()."""
        return [
            {
                "key": "service",
                "label": _("Услуга (доставка, монтаж)"),
                "icon": "fa-truck",
                "method": "action_pmk_add_service_line",
                "seq": 990,
            }
        ]

    def action_pmk_add_service_line(self):
        """Добавить строку услуги (доставка, монтаж…) прямо в счёт."""
        self.ensure_one()
        if self.pmk_is_revision or self.locked or self.state in ("cancel", "sent"):
            return False
        product = self._pmk_extra_service_product()
        if not product:
            return False
        self.env["sale.order.line"].create({
            "order_id": self.id,
            "product_id": product.id,
            "name": product.name,
            "product_uom_qty": 1.0,
            "price_unit": product.list_price or 0.0,
        })
        return False

    @api.model
    def pmk_quick_search_products(self, query="", partner_id=False, limit=8):
        """Быстрый поиск по каталогу продаж для нижней строки ввода в счёте."""
        q = (query or "").strip()
        domain = [("pmk_in_sales_catalog", "=", True)]
        if q:
            domain.append("|")
            domain.append(("name", "ilike", q))
            domain.append(("pmk_doc_ref", "ilike", q))
        tmpls = self.env["product.template"].search(domain, limit=limit * 2, order="name asc")
        if partner_id:
            partner = self.env["res.partner"].browse(int(partner_id)).exists()
            comm_id = (partner.commercial_partner_id or partner).id if partner else False
            if comm_id:
                tmpls = tmpls.sorted(key=lambda t: (0 if t.pmk_customer_id.id == comm_id else 1, t.name or ""))
        tmpls = tmpls[:limit]
        return [
            {
                "id": t.id,
                "name": t.name or "",
                "list_price": t.list_price or 0.0,
                "uom_name": t.uom_id.name if t.uom_id else "шт",
                "icon_key": t.pmk_prod_type or "metal",
                "categ_name": t.categ_id.name if t.categ_id else "",
                "customer_name": t.pmk_customer_id.name if t.pmk_customer_id else "",
                "doc_ref": t.pmk_doc_ref or "",
            }
            for t in tmpls
        ]

    def pmk_quick_add_lines(self, items):
        """Добавить одну или пачку строк из всегда открытой быстрой строки счёта.
        Поддерживает:
          • выбор готовой номенклатуры (product_tmpl_id);
          • ввод шифрами (мн 101-1 10шт, бф 1.1 м20 600 8шт, дэ 2500 0,45 8017 10шт,
            зонт 500х1000 0,65 8017 2шт, пластины, колодцы);
          • ввод новой индивидуальной позиции или услуги (автоопределение категории и заказчика).
        """
        import re as _re

        self.ensure_one()
        self.check_access("write")
        if self.pmk_is_revision or self.locked or self.state in ("cancel", "sent"):
            raise UserError(_("Счёт закрыт для правки."))

        Line = self.env["sale.order.line"]
        Tmpl = self.env["product.template"]
        expanders = (
            ("zk", "_pmk_try_expand_zk_text", "_pmk_apply_zk_expansion"),
            ("bolt", "_pmk_try_expand_bolt_text", "_pmk_apply_bolt_expansion"),
            ("kolodec", "_pmk_try_expand_kolodec_text", "_pmk_apply_kolodec_expansion"),
            ("vent", "_pmk_try_expand_vent_text", "_pmk_apply_vent_expansion"),
            ("dobor", "_pmk_try_expand_dobor_text", "_pmk_apply_dobor_expansion"),
            ("plate", "_pmk_try_expand_plate_text", "_pmk_apply_plate_expansion"),
        )
        qty_tail_re = _re.compile(r"(?:^|\s)(\d+(?:[.,]\d+)?)\s*шт\.?(?=\s|$)", _re.I)

        created_ids = []
        cipher_hits = 0
        next_seq = max(self.order_line.mapped("sequence") or [0]) + 10
        for raw in items or []:
            text = _re.sub(r"\s+", " ", str(raw.get("text") or "")).strip()
            tmpl_id = raw.get("product_tmpl_id") or False
            qty_explicit = raw.get("qty_explicit", False)
            qty = raw.get("qty")
            price = raw.get("price")
            try:
                qty_val = float(str(qty).replace(",", ".")) if qty not in (None, "", False) else None
            except (TypeError, ValueError):
                qty_val = None
            try:
                price_val = float(str(price).replace(",", ".")) if price not in (None, "", False) else None
            except (TypeError, ValueError):
                price_val = None

            if not text and not tmpl_id:
                continue

            # 1. Выбран готовый товар из выпадашки каталога
            if tmpl_id:
                tmpl = Tmpl.browse(int(tmpl_id)).exists()
                if not tmpl or not tmpl.product_variant_id:
                    continue
                vals = {
                    "order_id": self.id,
                    "sequence": next_seq,
                    "product_id": tmpl.product_variant_id.id,
                    "product_uom_qty": qty_val if (qty_val is not None and qty_val > 0) else 1.0,
                }
                if price_val is not None and price_val >= 0:
                    vals["price_unit"] = price_val
                elif tmpl.list_price:
                    vals["price_unit"] = tmpl.list_price
                line = Line.create(vals)
                next_seq += 10
                created_ids.append(line.id)
                continue

            # 2. Пробуем распознать как шифр (МН, БФ, ДЭ, Зонт, Пластина, Колодец)
            expanded_vals = None
            dummy = Line.new({"order_id": self.id})
            for _key, try_fn, apply_fn in expanders:
                if hasattr(dummy, try_fn) and hasattr(dummy, apply_fn):
                    info = getattr(dummy, try_fn)(text)
                    if info:
                        getattr(dummy, apply_fn)(info)
                        if dummy.product_id:
                            expanded_vals = {
                                "order_id": self.id,
                                "sequence": next_seq,
                                "product_id": dummy.product_id.id,
                                "name": dummy.name or info.get("name") or text,
                                "product_uom_qty": (
                                    qty_val
                                    if (qty_explicit and qty_val is not None and qty_val > 0)
                                    else (dummy.product_uom_qty or info.get("qty") or 1.0)
                                ),
                                "price_unit": (
                                    price_val
                                    if (price_val is not None and price_val > 0)
                                    else (dummy.price_unit or info.get("price_unit") or 0.0)
                                ),
                            }
                            if dummy.product_uom_id:
                                expanded_vals["product_uom_id"] = dummy.product_uom_id.id
                            cipher_hits += 1
                            break

            if expanded_vals:
                line = Line.create(expanded_vals)
                next_seq += 10
                created_ids.append(line.id)
                continue

            # 3. Обычная индивидуальная позиция / услуга
            clean_name = text
            parsed_qty = None
            if not qty_explicit:
                mq = qty_tail_re.search(clean_name)
                if mq:
                    try:
                        parsed_qty = float(mq.group(1).replace(",", "."))
                        clean_name = _re.sub(
                            r"\s+", " ", (clean_name[:mq.start()] + " " + clean_name[mq.end():])
                        ).strip(" ,;-") or text
                    except (TypeError, ValueError):
                        parsed_qty = None

            final_qty = (
                qty_val if (qty_explicit and qty_val is not None and qty_val > 0)
                else (parsed_qty if (parsed_qty and parsed_qty > 0) else (qty_val if (qty_val and qty_val > 0) else 1.0))
            )
            final_price = price_val if (price_val is not None and price_val >= 0) else 0.0

            tmpl_ctx = {
                "pmk_sales_quick_create": True,
                "partner_id": self.partner_id.id if self.partner_id else False,
            }
            if raw.get("prod_type"):
                tmpl_ctx["default_pmk_prod_type"] = raw["prod_type"]
            tmpl = Tmpl.with_context(**tmpl_ctx).create({
                "name": clean_name,
                "list_price": final_price,
                **({"pmk_prod_type": raw["prod_type"]} if raw.get("prod_type") else {}),
            })
            line = Line.create({
                "order_id": self.id,
                "sequence": next_seq,
                "product_id": tmpl.product_variant_id.id,
                "name": clean_name,
                "product_uom_qty": final_qty,
                "price_unit": final_price,
            })
            next_seq += 10
            created_ids.append(line.id)

        return {"count": len(created_ids), "cipher_hits": cipher_hits, "line_ids": created_ids}

    def pmk_dialog_session_lines(self, exclude_ids=None):
        """Вернуть строки счёта, добавленные за текущий сеанс справочника «+»."""
        self.ensure_one()
        excl = set(int(x) for x in (exclude_ids or []))
        lines = self.order_line.filtered(lambda l: not l.display_type and l.id not in excl)
        return [
            {
                "id": l.id,
                "name": l.name or (l.product_id.name if l.product_id else ""),
                "qty": l.product_uom_qty or 0.0,
                "uom_name": l.product_uom_id.name if l.product_uom_id else "шт",
                "price_unit": l.price_unit or 0.0,
                "price_total": l.price_total or 0.0,
                "icon_key": l.pmk_line_icon_key or "metal",
            }
            for l in lines
        ]

    def pmk_dialog_update_line(self, line_id, qty=None, price_unit=None):
        """Обновить количество или цену строки прямо из нижнего списка справочника «+»."""
        self.ensure_one()
        self.check_access("write")
        line = self.order_line.filtered(lambda l: l.id == int(line_id))
        if not line or line.pmk_from_spec:
            return False
        vals = {}
        if qty is not None:
            try:
                vals["product_uom_qty"] = max(0.0, float(str(qty).replace(",", ".")))
            except (TypeError, ValueError):
                pass
        if price_unit is not None:
            try:
                vals["price_unit"] = max(0.0, float(str(price_unit).replace(",", ".")))
            except (TypeError, ValueError):
                pass
        if vals:
            line.write(vals)
        return {
            "id": line.id,
            "qty": line.product_uom_qty,
            "price_unit": line.price_unit,
            "price_total": line.price_total,
        }

    def pmk_dialog_delete_lines(self, line_ids):
        """Удалить выбранные строки (кнопка × или «Отменить добавленное»)."""
        self.ensure_one()
        self.check_access("write")
        ids = {int(x) for x in (line_ids or [])}
        lines = self.order_line.filtered(lambda l: l.id in ids and not l.pmk_from_spec)
        if lines:
            lines.unlink()
        return True

    def pmk_sort_lines(self, mode="added"):
        """Отсортировать строки счёта:
          • 'category' — по производственным категориям (услуги в самом конце);
          • 'added' — по порядку добавления в счёт (id asc).
        """
        self.ensure_one()
        self.check_access("write")
        if self.pmk_is_revision or self.locked or self.state in ("cancel", "sent"):
            return False
        lines = self.order_line.filtered(lambda l: not l.display_type)
        if len(lines) < 2:
            return True
        cat_order = {
            "zk": 10,
            "bolt": 20,
            "vent": 30,
            "dobor": 40,
            "gutter": 50,
            "ebk": 60,
            "fence3d": 70,
            "plate": 80,
            "pile": 85,
            "kolodec": 90,
            "metal": 100,
            "other": 110,
            "service": 900,
        }
        if mode == "category":
            ordered = lines.sorted(
                key=lambda l: (
                    cat_order.get(l.pmk_line_icon_key or "metal", 100),
                    (l.name or "").lower(),
                    l.id,
                )
            )
        else:
            ordered = lines.sorted(key=lambda l: l.id)
        seq = 10
        for line in ordered:
            if line.sequence != seq:
                line.write({"sequence": seq})
            seq += 10
        return True

    def _pmk_fill_spec_product_details(self, spec, line, product):
        """Точка расширения для модулей типовых изделий (ТПР, болты, МН, опоры…):
        если строка счёта распознана как типовое изделие со спецификацией, заполняет
        product.line_ids через spec._pmk_konstr_put(...) и возвращает True."""
        return False

    pmk_mod_selected_count = fields.Integer(
        "Выбрано для модификации", compute="_compute_pmk_mod_selected_count",
    )

    @api.depends("order_line.pmk_mod_selected")
    def _compute_pmk_mod_selected_count(self):
        for order in self:
            order.pmk_mod_selected_count = len(
                order.order_line.filtered(lambda l: l.pmk_mod_selected and not l.display_type and not l.is_downpayment)
            )

    def action_pmk_open_modification(self, line_ids=None):
        """Открыть мастер модификации (покраска / гибка) для переданных или отмеченных позиций счёта."""
        self.ensure_one()
        if self.state in ("cancel", "sent") or self.locked or self.pmk_is_revision:
            raise UserError(_("Редактирование модификаций недоступно в текущем статусе счёта."))
        if line_ids:
            ids = [int(x) for x in line_ids]
            selected = self.order_line.filtered(
                lambda l: l.id in ids and not l.display_type and not l.is_downpayment
            )
        else:
            selected = self.order_line.filtered(
                lambda l: l.pmk_mod_selected and not l.display_type and not l.is_downpayment
            )
        if not selected:
            raise UserError(_("Отметьте квадратиками позиции в таблице, к которым нужно добавить покраску или гибку."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Модификация позиций"),
            "res_model": "pmk.line.mod.wizard",
            "view_mode": "form",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_line_ids": [(6, 0, selected.ids)],
            },
        }

    def pmk_apply_adj_pct(self, pct, line_ids=None):
        """Применить скидку (−) или наценку (+) в % к выбранным строкам или ко всему счёту."""
        self.ensure_one()
        if self.state in ("cancel", "sent") or self.locked or self.pmk_is_revision:
            raise UserError(_("Изменение скидки/наценки недоступно в текущем статусе счёта."))
        pct_val = float(pct or 0.0)
        if line_ids:
            ids = [int(x) for x in line_ids]
            target = self.order_line.filtered(
                lambda l: l.id in ids and not l.display_type and not l.is_downpayment
            )
        else:
            target = self.order_line.filtered(
                lambda l: not l.display_type and not l.is_downpayment
            )
        for line in target:
            base = line.pmk_adj_base_price if line.pmk_adj_base_price else (line.price_unit or 0.0)
            if not base:
                continue
            line.with_context(pmk_adj_internal=True).write({
                "pmk_adj_base_price": base,
                "pmk_adj_pct": pct_val,
                "price_unit": round(base * (1.0 + pct_val / 100.0), 2),
            })
        return {"ok": True, "count": len(target)}

    def action_pmk_doc_spec(self):
        """«Создать → Расчёт» в счёте: расчёт есть — открыть; нет — один
        расчёт сделки из строк счёта."""
        self.ensure_one()
        self._pmk_ensure_spec_record()
        return self.action_open_spec()

    def pmk_ensure_spec(self):
        """RPC для вкладки «Расчёт» внутри счёта: создаёт связанный расчёт
        СМ-… из строк счёта (если его ещё нет) и возвращает его id и имя."""
        self.ensure_one()
        spec = self._pmk_ensure_spec_record()
        return {"spec_id": spec.id, "spec_name": spec.name}

    def _pmk_spec_item_lines(self):
        """Несвязанные строки-изделия счёта (без услуг, заголовков и авансов)."""
        self.ensure_one()
        srv_categ = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        extra_srv = self._pmk_extra_service_product()
        lines = self.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and not l.pmk_from_spec
        )
        item_lines = self.env["sale.order.line"]
        for line in lines:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if not tmpl:
                continue
            if extra_srv and line.product_id == extra_srv:
                continue
            if (srv_categ and tmpl.categ_id == srv_categ) or tmpl.pmk_prod_type == "service":
                continue
            item_lines |= line
        return item_lines

    def _pmk_sync_or_ensure_spec_for_tab(self):
        """Для вкладок «Расчёт», «Раскрой», «Металл» в карточке счёта:
        если расчёта ещё нет, но в счёте уже есть изделия (в т.ч. счёт уже в
        работе/оплачен) — автоматически заводим расчёт и раскладываем позиции.
        Если расчёт уже есть — допереносим новые несвязанные позиции."""
        self.ensure_one()
        if self.pmk_is_revision:
            return self.pmk_spec_id
        if not self.pmk_spec_id:
            if self.state in ("draft", "sent", "sale") and self._pmk_spec_item_lines():
                return self._pmk_ensure_spec_record()
            return self.env["pmk.metal.spec"]
        if self.state in ("draft", "sent", "sale"):
            self._pmk_push_unlinked_lines_to_spec(self.pmk_spec_id)
        return self.pmk_spec_id

    def pmk_sync_calc_tab(self):
        """RPC для вкладки «Расчёт»: заводит расчёт (если есть изделия) или
        допереносит новые несвязанные позиции счёта и возвращает дашборд расчёта."""
        self.ensure_one()
        spec = self._pmk_sync_or_ensure_spec_for_tab()
        if not spec:
            return False
        return spec.pmk_invoice_calc_dashboard()

    def pmk_sync_metal_tab(self):
        """RPC для вкладки «Металл» внутри счёта: заводит/синхронизирует расчёт
        и возвращает сводку «Металл к закупке» (листы / бухты / метры / штуки)."""
        self.ensure_one()
        spec = self._pmk_sync_or_ensure_spec_for_tab()
        if not spec:
            return False
        return spec.pmk_metal_purchase_tab()

    def pmk_sync_cutting_tab(self):
        """RPC для вкладки «Раскрой» внутри счёта: заводит/синхронизирует расчёт
        и возвращает 4 секции раскроя (1D прокат, 2D лист/пластины, доборка, вентзонты)."""
        self.ensure_one()
        spec = self._pmk_sync_or_ensure_spec_for_tab()
        if not spec:
            return False
        return spec.pmk_cutting_tab()

    def action_pmk_metal_purchase_request(self):
        """Кнопка «Заявка на закупку» со вкладки «Металл» внутри счёта:
        формирует единую «Заявку на металл» (purchase.order) строго 1-в-1
        по выбранным форматам и позициям вкладки «Металл»."""
        self.ensure_one()
        if not self.pmk_spec_id:
            raise UserError(_("Сначала начните расчёт по счёту."))
        return self.pmk_spec_id.pmk_create_purchase_from_metal_tab(order=self)

    def _pmk_push_unlinked_lines_to_spec(self, spec):
        """Перенести в существующий расчёт строки-изделия счёта, добавленные
        после создания расчёта (not pmk_from_spec), с авторазбором спецификаций
        металла (вентзонты, доборка, закладные МН, болты, колодцы и др.)."""
        self.ensure_one()
        if not spec:
            return 0
        srv_categ = self.env.ref("pmk_orders.product_categ_services", raise_if_not_found=False)
        extra_srv = self._pmk_extra_service_product()
        lines = self.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and not l.pmk_from_spec
        )
        # Услуги (доставка, монтаж и т.п.) в расчёт металла не переносим
        item_lines = self.env["sale.order.line"]
        for line in lines:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if not tmpl:
                continue
            if extra_srv and line.product_id == extra_srv:
                continue
            if (srv_categ and tmpl.categ_id == srv_categ) or tmpl.pmk_prod_type == "service":
                continue
            item_lines |= line
        if not item_lines:
            return 0

        from .vent_invoice_wizard import _parse_vent_text
        from .dobor_invoice_wizard import _parse_dobor_text

        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        Spec = self.env["pmk.metal.spec"]
        has_vent_cat = "cat_vent" in Spec._fields
        has_dobor_cat = "cat_dobor" in Spec._fields

        vent_lines = self.env["sale.order.line"]
        dobor_lines = self.env["sale.order.line"]
        metal_lines = self.env["sale.order.line"]
        for line in item_lines:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if has_vent_cat and vent_tmpl and tmpl == vent_tmpl:
                vent_lines |= line
            elif has_dobor_cat and (
                (dobor_tmpl and tmpl == dobor_tmpl)
                or line.pmk_dobor_snapshot_json
                or (tmpl and getattr(tmpl, "pmk_prod_type", False) == "dobor")
            ):
                dobor_lines |= line
            else:
                metal_lines |= line

        spec_sudo = spec.sudo().with_context(pmk_orders_spec_writing=True)
        cat_vals = {}
        if metal_lines and "cat_metal" in Spec._fields and not spec_sudo.cat_metal:
            cat_vals["cat_metal"] = True
        if vent_lines and has_vent_cat and not spec_sudo.cat_vent:
            cat_vals["cat_vent"] = True
        if dobor_lines and has_dobor_cat and not spec_sudo.cat_dobor:
            cat_vals["cat_dobor"] = True
        if cat_vals:
            spec_sudo.write(cat_vals)

        # 1. Конструкции / закладные / болты / колодцы / арматурные каркасы
        for line in metal_lines.sudo():
            prod = self.env["pmk.metal.spec.product"].sudo().with_context(
                pmk_orders_spec_writing=True
            ).create({
                "spec_id": spec.id,
                "name": line.name or _("Изделие"),
                "qty": max(1, int(round(line.product_uom_qty or 1))),
                "price_customer_unit": line.price_unit,
            })
            self._pmk_fill_spec_product_details(spec, line, prod)
            line.with_context(**{SYNC: True, SKIP: True}).write({
                "pmk_from_spec": True,
                "pmk_spec_product_id": prod.id,
            })

        # 2. Вентзонты
        if vent_lines and spec_sudo.vent_order_ids:
            vent_order = spec_sudo.vent_order_ids[:1]
            existing_ids = set(vent_order.line_ids.ids)
            hood_model = self.env["pmk.vent.hood"].sudo()
            hood_defaults = hood_model.default_get(["coating_id", "sheet_id"])
            fallback_coating = (
                hood_defaults.get("coating_id")
                or self.env["pmk.dobor.coating"].sudo().search([], limit=1).id
                or False
            )
            fallback_sheet = hood_defaults.get("sheet_id") or False
            hood_cmds = []
            for line in vent_lines:
                parsed, _err = _parse_vent_text(self.env, line.name)
                vals = {
                    "width": parsed.get("width") or 0,
                    "length": parsed.get("length") or 0,
                    "qty": max(1, int(round(line.product_uom_qty or 1))),
                    "price_unit": line.price_unit,
                }
                if parsed.get("sves"):
                    vals["sves"] = parsed["sves"]
                sheet_id = parsed.get("sheet_id") or fallback_sheet
                if sheet_id:
                    vals["sheet_id"] = sheet_id
                coating_id = parsed.get("coating_id") or fallback_coating
                if coating_id:
                    vals["coating_id"] = coating_id
                hood_cmds.append(Command.create(vals))
            vent_order.with_context(pmk_orders_spec_writing=True).write({"line_ids": hood_cmds})
            new_hoods = vent_order.line_ids.filtered(lambda h: h.id not in existing_ids).sorted("id")
            for line, hood in zip(vent_lines.sudo(), new_hoods):
                line.with_context(**{SYNC: True, SKIP: True}).write({
                    "pmk_from_spec": True,
                    "pmk_vent_line_id": hood.id,
                })

        # 3. Доборные элементы
        if dobor_lines and spec_sudo.dobor_order_ids:
            import json as _json
            import re as _re
            dobor_order = spec_sudo.dobor_order_ids[:1]
            existing_ids = set(dobor_order.line_ids.ids)
            dobor_cmds = []
            for line in dobor_lines:
                parsed, _err = _parse_dobor_text(self.env, line.name)
                vals = {
                    "title": (parsed.get("title") or line.name or _("Доборный элемент"))[:250],
                    "plank_length": float(parsed.get("plank_length") or 2500.0),
                    "qty": max(1, int(round(line.product_uom_qty or 1))),
                    "price_unit": line.price_unit,
                }
                if parsed.get("sheet_id"):
                    vals["sheet_id"] = parsed["sheet_id"]
                if parsed.get("coating_id"):
                    vals["coating_id"] = parsed["coating_id"]
                if line.pmk_dobor_snapshot_json:
                    vals["profile_snapshot_json"] = line.pmk_dobor_snapshot_json
                else:
                    dev_expr = parsed.get("dev_expr") or ""
                    if dev_expr:
                        segs = []
                        for part in _re.split(r"\+", str(dev_expr)):
                            part = part.strip().replace(",", ".")
                            try:
                                val = float(part)
                            except ValueError:
                                val = 0.0
                            if val > 0:
                                segs.append({"len": val, "dir": (len(segs) % 2) * 90})
                        if segs:
                            vals["profile_snapshot_json"] = _json.dumps({
                                "start": {"x": 180, "y": 300},
                                "segs": segs,
                            })
                dobor_cmds.append(Command.create(vals))
            dobor_order.with_context(pmk_orders_spec_writing=True).write({"line_ids": dobor_cmds})
            new_dlines = dobor_order.line_ids.filtered(lambda d: d.id not in existing_ids).sorted("id")
            for line, dline in zip(dobor_lines.sudo(), new_dlines):
                line.with_context(**{SYNC: True, SKIP: True}).write({
                    "pmk_from_spec": True,
                    "pmk_dobor_line_id": dline.id,
                })

        return len(item_lines)

    def _pmk_ensure_spec_record(self):
        """Вернуть связанный расчёт или создать новый из строк счёта.
        Строки с типовыми товарами «Зонт вентиляционный» и «Доборный элемент»
        автоматически раскладываются в свои категории расчёта (cat_vent / cat_dobor)
        с размерами, металлом, цветом и ценой; остальные уходят в «Конструкции»."""
        self.ensure_one()
        if self.pmk_spec_id:
            return self.pmk_spec_id
        if self.pmk_is_revision:
            raise UserError(_("Это прежняя редакция счёта — расчёт ведётся в действующей версии."))
        if self.state == "cancel":
            raise UserError(_("Счёт отменён — расчёт к нему не заводится."))

        from .vent_invoice_wizard import _parse_vent_text
        from .dobor_invoice_wizard import _parse_dobor_text

        lines = self._pmk_spec_item_lines()
        vent_tmpl = self.env.ref("pmk_orders.product_vent_typical", raise_if_not_found=False)
        dobor_tmpl = self.env.ref("pmk_orders.product_dobor_typical", raise_if_not_found=False)
        Spec = self.env["pmk.metal.spec"]
        has_vent_cat = "cat_vent" in Spec._fields
        has_dobor_cat = "cat_dobor" in Spec._fields

        vent_lines = self.env["sale.order.line"]
        dobor_lines = self.env["sale.order.line"]
        metal_lines = self.env["sale.order.line"]
        for line in lines:
            tmpl = line.product_template_id or line.product_id.product_tmpl_id
            if has_vent_cat and vent_tmpl and tmpl == vent_tmpl:
                vent_lines |= line
            elif has_dobor_cat and (
                (dobor_tmpl and tmpl == dobor_tmpl)
                or line.pmk_dobor_snapshot_json
                or (tmpl and getattr(tmpl, "pmk_prod_type", False) == "dobor")
            ):
                dobor_lines |= line
            else:
                metal_lines |= line

        deal = self.opportunity_id
        spec_vals = {
            "opportunity_id": deal.id or False,
            "partner_id": self.partner_id.commercial_partner_id.id,
            "pmk_org_id": self.pmk_org_id.id or False,
            "note": deal.name or self.name,
            "product_ids": [Command.create({
                "name": line.name or _("Изделие"),
                "qty": max(1, int(round(line.product_uom_qty or 1))),
                "price_customer_unit": line.price_unit,
            }) for line in metal_lines],
        }
        if "cat_metal" in Spec._fields:
            spec_vals["cat_metal"] = bool(metal_lines) or (not vent_lines and not dobor_lines)
        if has_vent_cat:
            spec_vals["cat_vent"] = bool(vent_lines)
        if has_dobor_cat:
            spec_vals["cat_dobor"] = bool(dobor_lines)

        spec = Spec.with_context(mail_create_nolog=True).create(spec_vals)

        # Связываем конструкции и при наличии типовой спецификации заполняем детали металла
        for line, product in zip(metal_lines.sudo(), spec.product_ids.sorted("id")):
            self._pmk_fill_spec_product_details(spec, line, product)
            line.with_context(**{SYNC: True, SKIP: True}).write(
                {"pmk_from_spec": True, "pmk_spec_product_id": product.id})

        # Раскладываем вентзонты сразу в категорию «Вентзонты»
        if vent_lines and spec.vent_order_ids:
            vent_order = spec.vent_order_ids[:1]
            hood_cmds = []
            for line in vent_lines:
                parsed, _err = _parse_vent_text(self.env, line.name)
                vals = {
                    "width": parsed.get("width") or 0,
                    "length": parsed.get("length") or 0,
                    "qty": max(1, int(round(line.product_uom_qty or 1))),
                    "price_unit": line.price_unit,
                }
                if parsed.get("sves"):
                    vals["sves"] = parsed["sves"]
                if parsed.get("sheet_id"):
                    vals["sheet_id"] = parsed["sheet_id"]
                if parsed.get("coating_id"):
                    vals["coating_id"] = parsed["coating_id"]
                hood_cmds.append(Command.create(vals))
            vent_order.write({"line_ids": hood_cmds})
            for line, hood in zip(vent_lines.sudo(), vent_order.line_ids.sorted("id")):
                line.with_context(**{SYNC: True, SKIP: True}).write(
                    {"pmk_from_spec": True, "pmk_vent_line_id": hood.id})

        # Раскладываем доборные элементы сразу в категорию «Доборные элементы»
        if dobor_lines and spec.dobor_order_ids:
            import json as _json
            import re as _re
            dobor_order = spec.dobor_order_ids[:1]
            dobor_cmds = []
            for line in dobor_lines:
                parsed, _err = _parse_dobor_text(self.env, line.name)
                vals = {
                    "title": (parsed.get("title") or line.name or _("Доборный элемент"))[:250],
                    "plank_length": float(parsed.get("plank_length") or 2500.0),
                    "qty": max(1, int(round(line.product_uom_qty or 1))),
                    "price_unit": line.price_unit,
                }
                if parsed.get("sheet_id"):
                    vals["sheet_id"] = parsed["sheet_id"]
                if parsed.get("coating_id"):
                    vals["coating_id"] = parsed["coating_id"]
                if line.pmk_dobor_snapshot_json:
                    vals["profile_snapshot_json"] = line.pmk_dobor_snapshot_json
                else:
                    dev_expr = parsed.get("dev_expr") or ""
                    if dev_expr:
                        segs = []
                        for part in _re.split(r"\+", str(dev_expr)):
                            part = part.strip().replace(",", ".")
                            try:
                                val = float(part)
                            except ValueError:
                                val = 0.0
                            if val > 0:
                                segs.append({"len": val, "dir": (len(segs) % 2) * 90})
                        if segs:
                            vals["profile_snapshot_json"] = _json.dumps({
                                "start": {"x": 180, "y": 300},
                                "segs": segs,
                            })
                dobor_cmds.append(Command.create(vals))
            dobor_order.write({"line_ids": dobor_cmds})
            for line, dline in zip(dobor_lines.sudo(), dobor_order.line_ids.sorted("id")):
                line.with_context(**{SYNC: True, SKIP: True}).write(
                    {"pmk_from_spec": True, "pmk_dobor_line_id": dline.id})

        order = self.sudo().with_context(**{SYNC: True, SKIP: True, KEEP_APPROVAL: True})
        order.write({"pmk_spec_id": spec.id})

        parts = []
        if metal_lines:
            parts.append(_("конструкций — %d") % len(metal_lines))
        if dobor_lines:
            parts.append(_("доборки — %d") % len(dobor_lines))
        if vent_lines:
            parts.append(_("вентзонтов — %d") % len(vent_lines))
        summary = ", ".join(parts) or _("строк — %d") % len(lines)
        text = _("Расчёт %(spec)s заведён из счёта %(invoice)s: %(summary)s.",
                 spec=spec.name, invoice=self.display_name, summary=summary)
        self._pmk_note(text)
        spec.message_post(body=text, subtype_xmlid="mail.mt_note")
        return spec

    def action_pmk_doc_task(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": _("Задача"),
            "res_model": "mail.activity.schedule", "views": [(False, "form")], "target": "new",
            "context": {"active_model": self._name, "active_ids": self.ids, "active_id": self.id},
        }

    def action_pmk_doc_print_invoice(self):
        self.ensure_one()
        return self.env.ref("l10n_ru_doc.action_report_saleorder_new").report_action(self)

    def action_pmk_doc_print_kp(self):
        self.ensure_one()
        return self.pmk_spec_id.action_print_quotation()

    def action_open_spec(self):
        """Кнопка-счётчик «Расчёт» и «Изменить в расчёте» (шаг З-9)."""
        self.ensure_one()
        if not self.pmk_spec_id:
            raise UserError(_("У счёта нет расчёта: изделия в нём заведены руками."))
        return {
            "type": "ir.actions.act_window",
            "res_model": "pmk.metal.spec",
            "res_id": self.pmk_spec_id.id,
            "views": [(False, "form")],
            "target": "current",
        }

    def action_pmk_send_kp(self):
        """«Отправить КП» в счёте — то же окно письма, что у расчёта: КП уходит
        из расчёта счёта, после отправки счёт сам станет «Отправлен»."""
        self.ensure_one()
        if not self.pmk_spec_id:
            raise UserError(_("У счёта нет расчёта — КП отправляют из расчёта."))
        return self.pmk_spec_id.action_send_quotation()

    def action_pmk_new_revision(self):
        """«Новая редакция» у отправленного счёта (шаг З-9): поменять условия
        или услуги после отправки. Прежнее содержание — снимком (так счёт
        видел клиент), счёт — снова черновик «ред. N+1»: условия и услуги
        правятся, изделия идут за расчётом, согласование заново. Отправленным
        он станет, как обычно, по «Отправить КП»."""
        self.ensure_one()
        if self.pmk_is_revision:
            raise snapshot_error(self)
        if self.state != "sent":
            raise UserError(_(
                "Новая редакция — у отправленного счёта: черновик правится и так."))
        self.check_access("write")
        spec = self.pmk_spec_id.sudo()
        if not spec:
            raise UserError(_("У счёта нет расчёта — новую редакцию не собрать."))
        deal = self.opportunity_id.sudo() or spec.opportunity_id
        partner = self._pmk_invoice_partner(deal, spec)
        if not partner or not self._pmk_invoice_items(spec):
            raise UserError(_(
                "В расчёте %s нет клиента или цены клиенту ни у одного изделия — "
                "новую редакцию не собрать.", spec.name))
        org = spec.pmk_org_id or deal.pmk_org_id
        snapshot = self._pmk_new_revision(spec, partner, org, send=False)
        self._pmk_note(_(
            "Новая редакция %(label)s — снова черновик: условия и услуги правятся, изделия "
            "идут за расчётом. Прежняя (%(old)s) сохранена только для чтения.",
            label=self.pmk_revision_label, old=snapshot.pmk_revision_label))
        return self._pmk_form_action()

    def action_pmk_to_approval(self):
        """«На согласование»: руководителю — задача «Согласовать счёт» (без
        письма), в ленте — заметка. Ничего не блокирует."""
        for order in self:
            if order.pmk_is_revision:
                raise snapshot_error(order)
            if order.state != "draft":
                raise UserError(_(
                    "%s уже отправлен клиенту — согласуют черновик.", order.display_name))
            if order.pmk_approval != "none":
                continue
            approver = order._pmk_approver()
            order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "pending"})
            # Доработали и снова на согласование — задача «Доработать» сделана.
            order.sudo().activity_feedback(
                [ACT_REWORK], feedback=_("Доработан и передан на согласование."))
            if approver:
                order.sudo().with_context(mail_activity_quick_update=True).activity_schedule(
                    ACT_APPROVE, user_id=approver.id,
                    note=_("Счёт %(name)s на %(total)s ждёт согласования. Менеджер — %(user)s.",
                           name=order.display_name,
                           total=money_text(order.env, order.amount_total, order.currency_id),
                           user=self.env.user.name))
                order._pmk_note(_("Передан на согласование: %s.", approver.name))
            else:
                order._pmk_note(_(
                    "Передан на согласование, но согласующего нет: дайте кому-нибудь "
                    "группу «Руководитель: согласует счета»."))
        return True

    def _pmk_approver(self):
        """Кому согласовывать: руководитель команды продаж счёта, если он
        согласующий, иначе первый согласующий."""
        self.ensure_one()
        group = self.env.ref(APPROVER_GROUP, raise_if_not_found=False)
        if not group:
            return self.env["res.users"]
        users = group.sudo().all_user_ids.filtered(lambda u: u.active and not u.share)
        leader = self.team_id.sudo().user_id
        if leader and leader in users:
            return leader
        return users.sorted("id")[:1]

    def _pmk_check_approver(self):
        if not self.env.user.has_group(APPROVER_GROUP):
            raise AccessError(_(
                "Согласует счета руководитель (группа «Руководитель: согласует счета»)."))

    def action_pmk_approve(self):
        """«Согласовано» — только руководителю (проверка на сервере)."""
        self._pmk_check_approver()
        for order in self:
            if order.pmk_is_revision:
                raise snapshot_error(order)
            if order.state != "draft":
                raise UserError(_("%s уже отправлен клиенту.", order.display_name))
            if order.pmk_approval == "approved":
                continue
            order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "approved"})
            order.sudo().activity_feedback([ACT_APPROVE], feedback=_("Согласовано."))
            order._pmk_note(_("Согласовано: %s.", self.env.user.name))
        return True

    def action_pmk_return(self):
        """«Вернуть на доработку» — окно с обязательным комментарием."""
        self._pmk_check_approver()
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Вернуть на доработку"),
            "res_model": "pmk.orders.return.wizard",
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def _pmk_return_to_rework(self, comment):
        self._pmk_check_approver()
        for order in self:
            if order.state != "draft":
                raise UserError(_("%s уже отправлен клиенту.", order.display_name))
            order.sudo().with_context(**{KEEP_APPROVAL: True}).write({"pmk_approval": "none"})
            order.sudo().activity_feedback(
                [ACT_APPROVE], feedback=_("Вернул на доработку: %s", comment))
            manager = order.user_id or order.create_uid
            if manager:
                order.sudo().with_context(mail_activity_quick_update=True).activity_schedule(
                    ACT_REWORK, user_id=manager.id, note=comment)
            order._pmk_note(_("Вернул на доработку (%(user)s): %(comment)s",
                              user=self.env.user.name, comment=comment))
        return True

    # ─── Счёт из расчёта ────────────────────────────────────────────────
    @api.model
    def _pmk_priced_products(self, spec):
        """Изделия с ценой клиенту — как в печати КП (без цены в КП не идут)."""
        return spec.product_ids.filtered(lambda product: product.price_customer_unit)

    @api.model
    def _pmk_invoice_items(self, spec):
        """Строки черновика счёта из расчёта: берём ВСЕ изделия, доборку и вентзонты
        (даже если цена ещё 0 — чтобы позиции не «пропадали» из счёта до окончания
        расчёта; статус расчёта показывается цветной точкой рядом с ценой).
        Ключ строки — откуда она: ("p", изделие) / ("d", позиция доборки) / ("v", зонт)."""
        metal = "cat_metal" not in spec._fields or spec.cat_metal
        items = [{"key": ("p", p.id), "name": p.name or "", "qty": p.qty, "price": p.price_customer_unit or 0.0,
                  "sequence": p.sequence, "link": {"pmk_spec_product_id": p.id}}
                 for p in (spec.product_ids if metal else [])]
        if "cat_dobor" in spec._fields and spec.cat_dobor:
            for line in spec.dobor_order_ids.line_ids:
                items.append({
                    "key": ("d", line.id),
                    "name": "Доборный элемент «%s», %s, длина %g мм" % (
                        line.display_name, line.coating_id.name or "без покрытия", line.plank_length),
                    "qty": line.qty, "price": line.price_unit or 0.0, "sequence": 1000 + line.sequence,
                    "link": {"pmk_dobor_line_id": line.id}})
        if "cat_vent" in spec._fields and spec.cat_vent:
            for line in spec.vent_order_ids.line_ids:
                hood_sz = line.hood_size or ""
                shaft_sz = line.shaft_size or ("%d × %d" % (line.length or 0, line.width or 0))
                thick_part = ""
                if line.sheet_id and line.sheet_id.thickness_mm:
                    thick_part = ", %s мм" % (("%g" % line.sheet_id.thickness_mm).replace(".", ","))
                items.append({
                    "key": ("v", line.id),
                    "name": "Вентзонт %s мм (шахта %s мм)%s, %s" % (
                        hood_sz, shaft_sz, thick_part, line.coating_id.name or "без покрытия"),
                    "qty": line.qty, "price": round(line.price_unit or 0.0), "sequence": 2000 + line.sequence,
                    "link": {"pmk_vent_line_id": line.id}})
        return items

    @api.model
    def _pmk_unpriced_names(self, spec):
        """Что без цены клиенту и в счёт не попало — изделия, позиции доборки, зонты."""
        names = []
        if "cat_metal" not in spec._fields or spec.cat_metal:
            names = (spec.product_ids - self._pmk_priced_products(spec)).mapped("name")
        if "cat_dobor" in spec._fields and spec.cat_dobor:
            names += spec.dobor_order_ids.line_ids.filtered(lambda l: not l.price_unit).mapped("display_name")
        if "cat_vent" in spec._fields and spec.cat_vent:
            names += spec.vent_order_ids.line_ids.filtered(lambda l: not l.price_unit).mapped("display_name")
        return names

    @staticmethod
    def _pmk_line_key(line):
        if line.pmk_spec_product_id:
            return ("p", line.pmk_spec_product_id.id)
        if line.pmk_dobor_line_id:
            return ("d", line.pmk_dobor_line_id.id)
        if line.pmk_vent_line_id:
            return ("v", line.pmk_vent_line_id.id)
        return ("x", 0)

    @api.model
    def _pmk_invoice_partner(self, deal, spec):
        """Клиент счёта — компания клиента сделки, иначе расчёта."""
        return (deal.partner_id or spec.partner_id).commercial_partner_id

    @api.model
    def _pmk_spec_signature(self, spec, partner, org):
        """Что уходит клиенту: изделия (название, количество, цена), клиент,
        организация. Совпало с действующим счётом — редакция не нужна.
        Услуги (строки не из расчёта) в подпись не входят."""
        currency = spec.currency_id or self.env.company.currency_id
        rows = sorted(
            (item["key"], (item["name"] or "").strip(), round(float(item["qty"] or 0), 3),
             currency.round(item["price"]))
            for item in self._pmk_invoice_items(spec))
        return (tuple(rows), partner.id, org.id or False)

    def _pmk_signature(self):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        rows = sorted(
            (self._pmk_line_key(line), (line.name or "").strip(),
             round(line.product_uom_qty, 3), currency.round(line.price_unit))
            for line in self.order_line.filtered("pmk_from_spec"))
        return (tuple(rows), self.partner_id.id, self.pmk_org_id.id or False)

    @api.model
    def _pmk_service_product(self):
        template = self.env.ref("pmk_orders.product_mk_service", raise_if_not_found=False)
        return template.product_variant_id if template else self.env["product.product"]

    @api.model
    def _pmk_extra_service_product(self):
        """Товар строк «Добавить услугу» (шаг З-9): доставка, монтаж и прочее."""
        template = self.env.ref("pmk_orders.product_extra_service", raise_if_not_found=False)
        return template.sudo().product_variant_id.with_env(self.env) if template \
            else self.env["product.product"]

    @api.model
    def _pmk_typical_product_id(self, kind, name):
        """Определить типовой товар для строки расчёта (чтобы синхронизация не
        затирала «Фундаментный болт», «Закладное изделие», «Вентзонт», «Доборный элемент»,
        «Пластина» обратно на служебное «Изготовление металлоконструкций»)."""
        xml_id = None
        if kind == "d":
            if "pmk.dobor.template" in self.env and name:
                low_name = (name or "").strip().lower()
                for dt in self.env["pmk.dobor.template"].sudo().search([("active", "=", True), ("product_tmpl_id", "!=", False)]):
                    dt_low = (dt.name or "").strip().lower()
                    if dt_low and (low_name == dt_low or low_name.startswith(dt_low + " ") or low_name.startswith(dt_low + "(")):
                        if dt.product_tmpl_id.product_variant_id:
                            return dt.product_tmpl_id.product_variant_id.id
            xml_id = "pmk_orders.product_dobor_typical"
        elif kind == "v":
            xml_id = "pmk_orders.product_vent_typical"
        else:
            low = (name or "").strip().lower()
            if low.startswith(("болт фундаментный", "фундаментный болт")):
                xml_id = "pmk_bolt.product_bolt_typical"
            elif low.startswith("закладная деталь"):
                xml_id = "pmk_zakladnye.product_zk_typical"
            elif low.startswith("пластина "):
                xml_id = "pmk_orders.product_plate_typical"
            elif (low.startswith(("стремянка", "скоба ходовая", "элемент соединительный",
                                  "соединительный элемент", "проставка монтажная",
                                  "звено ограждения", "крышка металлическая"))
                  or "тпр 901-09" in low or "тпр 902-09" in low):
                xml_id = "pmk_kolodec.product_kolodec_typical"
            elif low.startswith("вентзонт "):
                xml_id = "pmk_orders.product_vent_typical"
            elif "(разв." in low:
                xml_id = "pmk_orders.product_dobor_typical"
        if xml_id:
            tmpl = self.env.ref(xml_id, raise_if_not_found=False)
            if tmpl and tmpl.product_variant_id:
                return tmpl.product_variant_id.id
        return self._pmk_service_product().id

    @api.model
    def _pmk_line_vals(self, item):
        """item — строка _pmk_invoice_items (словарь)."""
        kind = item["key"][0] if item.get("key") else "p"
        product_id = item.get("product_id") or self._pmk_typical_product_id(kind, item.get("name"))
        return dict({
            "product_id": product_id,
            "name": item["name"],
            "product_uom_qty": item["qty"],
            "product_uom_id": self.env.ref("uom.product_uom_unit").id,
            # Цена — ручная для ядра: _compute_price_unit (зависит от
            # количества) не перетирает цену, если technical_price_unit ≠
            # price_unit. Без явного 0 ядро при создании ставит technical =
            # price (sale_order_line._add_precomputed_values), и смена одного
            # количества в расчёте сбросила бы цену в цену товара — 0 ₽.
            "price_unit": item["price"],
            "technical_price_unit": 0.0,
            "sequence": item["sequence"],
            "pmk_from_spec": True,
        }, **item["link"])

    @api.model
    def _pmk_invoice_items_ordered(self, spec):
        """Строки счёта в порядке сводки «Металлоизделия» (№312, Антон 23.10.2026: порядок в сводке
        сквозной — он же порядок в КП и счёте). Строки, которых нет в сводке, — после, как были."""
        items = self._pmk_invoice_items(spec)
        kinds = {"metal": "p", "manual": "p", "dobor": "d", "vent": "v", "bolt": "b"}
        rank = {}
        if "pmk_summary" in spec._fields:
            for number, row in enumerate((spec.pmk_summary or {}).get("rows", [])):
                kind, _sep, rid = str(row.get("key") or "").partition("-")
                if rid.isdigit() and row.get("source") in kinds:
                    rank[(kinds[row["source"]], int(rid))] = number
        ordered = sorted(enumerate(items), key=lambda pair: (rank.get(pair[1]["key"], 10 ** 6), pair[0]))
        result = []
        for number, (_i, item) in enumerate(ordered, 1):
            result.append(dict(item, sequence=number * 10))
        return result

    @api.model
    def _pmk_line_commands(self, spec):
        return [Command.create(self._pmk_line_vals(item))
                for item in self._pmk_invoice_items_ordered(spec)]

    def _pmk_sync_line_commands(self, spec):
        """Строки-изделия черновика = изделия расчёта с ценой: совпавшие по
        изделию правятся на месте, новые заводятся, лишние удаляются. Строки не
        из расчёта (услуги) не трогаются."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        wanted = {item["key"]: item for item in self._pmk_invoice_items_ordered(spec)}
        commands, seen = [], set()
        for line in self.order_line.filtered("pmk_from_spec"):
            key = self._pmk_line_key(line)
            if key not in wanted or key in seen:
                commands.append(Command.delete(line.id))
                continue
            seen.add(key)
            item = wanted[key]
            vals = {}
            wanted_pid = item.get("product_id") or self._pmk_typical_product_id(key[0], item.get("name"))
            if wanted_pid and line.product_id.id != wanted_pid:
                vals["product_id"] = wanted_pid
                vals["name"] = item["name"]
                vals["price_unit"] = item["price"]
                vals["technical_price_unit"] = 0.0
            if (line.name or "") != (item["name"] or ""):
                vals["name"] = item["name"]
            if float_compare(line.product_uom_qty, item["qty"], precision_digits=3):
                vals["product_uom_qty"] = item["qty"]
            # Не затираем цену, заданную менеджером в счёте, нулём из расчёта, если в расчёте цена клиенту 0
            eff_price = item["price"] if item["price"] > 0 else (line.price_unit or 0.0)
            if (currency.compare_amounts(line.price_unit, eff_price)
                    or "product_uom_qty" in vals or line.technical_price_unit):
                # Цена пишется вместе с количеством: записанное поле ядро в
                # том же проходе не пересчитывает; technical = 0 — цена
                # остаётся «ручной» и дальше (и у строк, заведённых до
                # исправления, где technical = price).
                vals["price_unit"] = eff_price
                vals["technical_price_unit"] = 0.0
            if line.sequence != item["sequence"]:
                vals["sequence"] = item["sequence"]
            if vals:
                commands.append(Command.update(line.id, vals))
        commands += [Command.create(self._pmk_line_vals(item))
                     for key, item in wanted.items() if key not in seen]
        return commands

    @api.model
    def _pmk_create_from_spec(self, deal, spec, partner, org):
        """Черновик счёта из расчёта (шаг З-9: отправленным его делает
        _pmk_mark_sent — «Отправить КП» или перенос сделки руками)."""
        vals = {
            "partner_id": partner.id,
            "opportunity_id": deal.id,
            "pmk_org_id": org.id or False,
            "pmk_spec_id": spec.id,
            "origin": spec.name,
            "company_id": (spec.company_id or deal.company_id or self.env.company).id,
            # Прайс-листы выключены, и счёт в валюте компании — валюте
            # расчёта. Пустой прайс-лист держит это и тогда, когда группу
            # прайс-листов включат (Default на боевой — в USD).
            "pricelist_id": False,
            "order_line": self._pmk_line_commands(spec),
        }
        if deal.user_id:
            vals["user_id"] = deal.user_id.id
        if deal.team_id:
            vals["team_id"] = deal.team_id.id
        if "sale_order_template_id" in self._fields:
            # Шаблон КП (sale_management) прислал бы клиенту письмо при
            # подтверждении — у счёта из расчёта шаблона нет.
            vals["sale_order_template_id"] = False
        # Без чужих default_* (контекст формы сделки, окна письма КП).
        Order = ru_env(self.sudo().with_context(clean_context(self.env.context)))
        return Order.with_context(mail_auto_subscribe_no_notify=True).create(vals)

    def _pmk_create_blank(self, deal, partner, org):
        """Черновик счёта БЕЗ расчёта — «Создать → Счёт» в сделке, когда
        изделие типовое (воронка «сделка → счёт», Антон 20.10.2026). Одна
        строка «Изделие» — название, количество и цену вписывает менеджер;
        справочник типовых изделий — этап 4 плана."""
        vals = {
            "partner_id": partner.id,
            "opportunity_id": deal.id,
            "pmk_org_id": org.id or False,
            "origin": deal.display_name,
            "company_id": (deal.company_id or self.env.company).id,
            "pricelist_id": False,
        }
        if deal.user_id:
            vals["user_id"] = deal.user_id.id
        if deal.team_id:
            vals["team_id"] = deal.team_id.id
        if "sale_order_template_id" in self._fields:
            vals["sale_order_template_id"] = False
        Order = ru_env(self.sudo().with_context(clean_context(self.env.context)))
        return Order.with_context(mail_auto_subscribe_no_notify=True).create(vals)

    def _pmk_sync_from_spec(self, spec=None):
        """Черновик идёт за расчётом: строки-изделия, клиент, организация, сам
        расчёт (переключение на другой расчёт сделки). Вернёт True, если
        изменилось то, что уходит клиенту. Согласованный черновик — снова
        «Черновик» с заметкой."""
        self.ensure_one()
        order = ru_env(self.sudo().with_context(**{
            SYNC: True, KEEP_APPROVAL: True, SKIP: True,
            "mail_auto_subscribe_no_notify": True}))
        spec = (spec or order.pmk_spec_id).sudo()
        if not spec or order.state != "draft" or order.pmk_is_revision:
            return False
        before = order._pmk_signature()
        deal = order.opportunity_id or spec.opportunity_id
        partner = self._pmk_invoice_partner(deal, spec)
        org = spec.pmk_org_id or deal.pmk_org_id
        vals = {}
        if partner and order.partner_id != partner:
            # Смена клиента пересчитала бы срок оплаты и прайс-лист (ядро):
            # срок — выбранный менеджером, прайс-листа нет (валюта компании).
            vals.update(partner_id=partner.id, pricelist_id=False,
                        payment_term_id=order.payment_term_id.id or False)
        if org and order.pmk_org_id != org:
            vals["pmk_org_id"] = org.id
        if order.pmk_spec_id != spec:
            vals.update(pmk_spec_id=spec.id, origin=spec.name)
        commands = order._pmk_sync_line_commands(spec)
        if commands:
            vals["order_line"] = commands
        if vals:
            order.write(vals)
        changed = order._pmk_signature() != before
        if changed and order.pmk_approval == "approved":
            order._pmk_reset_approval(_(
                "Расчёт %s изменён после согласования — счёт снова «Черновик»: согласуйте "
                "заново.", spec.name))
        return changed

    def _pmk_mark_sent(self, note=None):
        """Черновик или отменённый — «Отправлен»."""
        for order in ru_env(self.sudo().with_context(mail_auto_subscribe_no_notify=True)):
            if order.state in ("cancel", "sent"):
                if order.locked:
                    order.action_unlock()
                order.action_draft()
            if order.state == "draft":
                order.action_quotation_sent()
            if note:
                order._pmk_note(note)

    def _pmk_snapshot_line_vals(self, line):
        return {
            "sequence": line.sequence,
            "display_type": line.display_type or False,
            "product_id": line.product_id.id or False,
            "name": line.name,
            "product_uom_qty": line.product_uom_qty,
            "product_uom_id": line.product_uom_id.id or False,
            "price_unit": line.price_unit,
            "technical_price_unit": line.technical_price_unit,
            "discount": line.discount,
            "tax_ids": [Command.set(line.tax_ids.ids)],
            "pmk_spec_product_id": line.pmk_spec_product_id.id or False,
            "pmk_from_spec": line.pmk_from_spec,
        }

    def _pmk_make_snapshot(self):
        """Прежняя редакция: копия явными значениями, отменена и заблокирована."""
        self.ensure_one()
        order = self.sudo()
        vals = {
            "name": order.name,
            "partner_id": order.partner_id.id,
            "partner_invoice_id": order.partner_invoice_id.id,
            "partner_shipping_id": order.partner_shipping_id.id,
            "pmk_org_id": order.pmk_org_id.id or False,
            "pmk_spec_id": order.pmk_spec_id.id or False,
            "pmk_is_revision": True,
            "pmk_revision": order.pmk_revision or 1,
            "pmk_revision_of_id": order.id,
            # Без сделки: снимок не считается счётом сделки (счётчики
            # sale_crm, «Связи», _pmk_current_invoice).
            "opportunity_id": False,
            "company_id": order.company_id.id,
            "date_order": order.date_order,
            "validity_date": order.validity_date,
            "user_id": order.user_id.id or False,
            "team_id": order.team_id.id or False,
            "pricelist_id": order.pricelist_id.id or False,
            "fiscal_position_id": order.fiscal_position_id.id or False,
            "payment_term_id": order.payment_term_id.id or False,
            "note": order.note,
            "origin": order.origin,
            "client_order_ref": order.client_order_ref,
            # Шаг З-9: условия и согласование — как уходили клиенту.
            "pmk_approval": order.pmk_approval,
            "pmk_sent_date": order.pmk_sent_date,
            **{name: order[name] for name in TERMS_FIELDS},
            "order_line": [Command.create(self._pmk_snapshot_line_vals(line))
                           for line in order.order_line],
        }
        if "sale_order_template_id" in self._fields:
            vals["sale_order_template_id"] = False
        frozen = ru_env(self.env["sale.order"].sudo().with_context(
            clean_context(self.env.context))).with_context(**{
                FREEZE: True, SKIP: True, KEEP_APPROVAL: True,
                "mail_create_nolog": True, "mail_create_nosubscribe": True,
                "mail_notrack": True, "mail_auto_subscribe_no_notify": True,
            })
        snapshot = frozen.create(vals)
        snapshot.write({"state": "cancel", "locked": True})
        snapshot._message_log(body=Markup(_(
            "Прежняя редакция счёта %(name)s (%(label)s): так он уходил клиенту до "
            "следующей редакции. Только для чтения.")) % {
                "name": order.name, "label": snapshot.pmk_revision_label})
        return snapshot

    def _pmk_new_revision(self, spec, partner, org, send=True):
        """Новая редакция действующего счёта: снимок прежней, строки изделий
        заново из расчёта, номер редакции +1, снова «Отправлен» (send) или
        «Черновик».

        Строки-услуги (не из расчёта: доставка, монтаж) переносятся как есть.
        Согласование относилось к прошлой редакции — сбрасывается."""
        self.ensure_one()
        snapshot = self._pmk_make_snapshot()
        order = ru_env(self.sudo().with_context(**{
            SYNC: True, KEEP_APPROVAL: True, "mail_auto_subscribe_no_notify": True}))
        if order.locked:
            order.action_unlock()
        if order.state in ("sent", "cancel"):
            order.action_draft()
        order.order_line.filtered("pmk_from_spec").unlink()
        vals = {
            "pmk_org_id": org.id or False,
            "pmk_spec_id": spec.id,
            "origin": spec.name,
            "pmk_revision": (order.pmk_revision or 1) + 1,
            "pmk_approval": "none",
            # Дата редакции — сегодня: от неё налог режима (организация могла
            # перейти на УСН) и срок действия.
            "date_order": fields.Datetime.now(),
            "order_line": self._pmk_line_commands(spec),
        }
        if order.partner_id != partner:
            vals.update(partner_id=partner.id, pricelist_id=False,
                        payment_term_id=order.payment_term_id.id or False)
        order.write(vals)
        order.activity_unlink([ACT_APPROVE])
        if send:
            order.action_quotation_sent()
        return snapshot

    def _pmk_reopen_draft(self, spec, partner, org):
        """Отменённый счёт сделки в работе — снова «Черновик» из расчёта
        (кнопка «Счёт» в расчёте). Уже уходил клиенту и расчёт с тех пор
        изменился — прежнее содержание сохраняется редакцией (как при
        «Отправить КП»)."""
        self.ensure_one()
        wanted = self._pmk_spec_signature(spec, partner, org)
        if self.pmk_sent_date and self._pmk_signature() != wanted:
            self._pmk_new_revision(spec, partner, org, send=False)
            return self
        order = ru_env(self.sudo().with_context(mail_auto_subscribe_no_notify=True))
        if order.locked:
            order.action_unlock()
        order.action_draft()
        self._pmk_sync_from_spec(spec)
        return self

    def _pmk_form_action(self):
        """Форма счёта (из кнопок расчёта и сделки): без «Новое»."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.display_name,
            "res_model": "sale.order",
            "res_id": self.id,
            "views": [(self.env.ref("sale.view_order_form").id, "form")],
            "target": "current",
            "context": {"create": False},
        }

    @api.model
    def pmk_list_status_counts(self):
        """Быстрые счётчики статусов для пилюль-фильтров в списке счетов."""
        rows = self._read_group(
            [("pmk_is_revision", "=", False)],
            ["pmk_status"],
            ["__count"],
        )
        counts = {"all": 0, "pmk_draft": 0, "pmk_issued": 0, "pmk_in_work": 0, "pmk_cancelled": 0}
        for status, cnt in rows:
            counts["all"] += cnt
            if status == "draft":
                counts["pmk_draft"] += cnt
            elif status == "sent":
                counts["pmk_issued"] += cnt
            elif status == "sale":
                counts["pmk_in_work"] += cnt
            elif status == "cancel":
                counts["pmk_cancelled"] += cnt
        return counts


def _plural_days(n):
    """«день / дня / дней» к числу: «1 раб. день», «3 раб. дня», «20 раб. дней»."""
    n = abs(int(n or 0))
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "дня"
    return "дней"
