# -*- coding: utf-8 -*-
"""Оплата счёта от банка + постоплата + синхронизация статуса в МойСклад.

Поступление (pmk_bank) нашло счёт покупателю (как созданный в Odoo, так и
пришедший из МоегоСклада) либо привязано вручную в разделе «Финансы»:
  • сумма прибавляется к «Оплачено по банку» счёта (частичные оплаты складываются);
  • если счёт в черновике/выставлен — подтверждается (создаётся «Заказ в работе»);
  • сделка — в «Оплачено / в работе»;
  • в МоёмСкладе автоматически выставляется статус «Оплачен» (полная оплата)
    или «Предоплата получена» (частичная).

Постоплата (кнопка «В работу (постоплата)»):
  • ставит pmk_postpay=True, подтверждает заказ (строка в «Заказах в работе»),
    двигает сделку в «В работе», в МоёмСкладе ставит статус «Постоплата»;
  • когда позже приходит оплата из банка — долг закрывается и статус в МС
    автоматически меняется на «Оплачен».
"""
from odoo import _, api, fields, models

STAGE_IN_WORK = "pmk_deal.stage_in_work"


class SaleOrderBankPaid(models.Model):
    _inherit = "sale.order"

    pmk_bank_paid = fields.Monetary(
        "Оплачено по банку", copy=False, readonly=True,
        help="Сумма поступлений по этому счёту из банка (автоматически и при ручной привязке).")
    pmk_postpay = fields.Boolean(
        "Постоплата", copy=False, tracking=True,
        help="Заказ запущен в работу по постоплате (до поступления оплаты).")
    pmk_debt = fields.Monetary(
        "Остаток к оплате", compute="_compute_pmk_debt", store=True,
        currency_field="currency_id",
        help="Сколько осталось доплатить по счёту (Сумма счёта − Оплачено по банку).")
    pmk_pay_status = fields.Selection(
        [
            ("unpaid", "Не оплачен"),
            ("postpay", "Постоплата"),
            ("partial", "Предоплата"),
            ("paid", "Оплачен"),
        ],
        string="Статус оплаты",
        compute="_compute_pmk_debt",
        store=True,
    )

    @api.depends("amount_total", "pmk_bank_paid", "pmk_postpay")
    def _compute_pmk_debt(self):
        for order in self:
            total = float(order.amount_total or 0.0)
            paid = float(order.pmk_bank_paid or 0.0)
            debt = max(0.0, round(total - paid, 2))
            order.pmk_debt = debt
            if total > 0 and paid >= total - 1.0:
                order.pmk_pay_status = "paid"
            elif paid > 0.01:
                order.pmk_pay_status = "partial"
            elif order.pmk_postpay:
                order.pmk_pay_status = "postpay"
            else:
                order.pmk_pay_status = "unpaid"

    def _pmk_is_odoo_invoice(self):
        """Принимаем оплаты для любых счетов (и из Odoo, и из МоегоСклада), кроме ревизий."""
        self.ensure_one()
        return not self.pmk_is_revision

    def _pmk_bank_paid(self, amount, day, label):
        """Поступление amount от day (label — «Модульбанк, п/п 123») по этому счёту. True — отмечено."""
        self.ensure_one()
        order = self.sudo()
        if not order._pmk_is_odoo_invoice() or order.state == "cancel" or amount <= 0:
            return False
        day = day or fields.Date.context_today(self)
        order.pmk_bank_paid += amount
        lead = order.opportunity_id

        def rub(value):
            return lead._pmk_money(value, order.currency_id) if lead else "%.2f" % value

        order.message_post(body=_(
            "Оплата по банку: %(money)s от %(day)s (%(label)s). Всего оплачено по банку: %(total)s из %(invoice)s.",
            money=rub(amount), day=day.strftime("%d.%m.%Y"), label=label,
            total=rub(order.pmk_bank_paid), invoice=rub(order.amount_total),
        ))

        if order.state in ("draft", "sent"):
            order.with_context(pmk_ms_sync=True).action_confirm()

        if lead:
            in_work = self.env.ref(STAGE_IN_WORK, raise_if_not_found=False)
            if in_work and lead.active and not lead.stage_id.is_won and lead.stage_id != in_work \
                    and getattr(lead, "won_status", "") != "lost":
                lead._pmk_doc_stage(STAGE_IN_WORK)
            lead._pmk_orders_safely("_pmk_won_payment", order.pmk_bank_paid, day, False)

        is_full = order.amount_total > 0 and order.pmk_bank_paid >= order.amount_total - 1.0
        if is_full and order.pmk_postpay:
            order.pmk_postpay = False

        if "pmk_ms_paid_on" in order._fields and not order.pmk_ms_paid_on:
            order.with_context(pmk_ms_sync=True).pmk_ms_paid_on = day

        order._pmk_sync_tasks_after_payment(paid_day=day)

        if hasattr(order, "_pmk_ms_push_state") and getattr(order, "pmk_ms_id", False):
            ms_state = "Оплачен" if is_full else "Предоплата получена"
            order._pmk_ms_push_state(ms_state)
        return True

    def action_pmk_postpay_start(self):
        """Запустить заказ в работу по постоплате (без предоплаты)."""
        for order in self:
            if order.state == "cancel":
                continue
            today = fields.Date.context_today(self)
            order.pmk_postpay = True
            if order.state in ("draft", "sent"):
                order.action_confirm()
            lead = order.opportunity_id
            if lead:
                in_work = self.env.ref(STAGE_IN_WORK, raise_if_not_found=False)
                if in_work and lead.active and not lead.stage_id.is_won and lead.stage_id != in_work \
                        and getattr(lead, "won_status", "") != "lost":
                    lead._pmk_doc_stage(STAGE_IN_WORK)
            if "pmk_ms_paid_on" in order._fields and not order.pmk_ms_paid_on:
                order.sudo().with_context(pmk_ms_sync=True).pmk_ms_paid_on = today
            order._pmk_sync_tasks_after_payment()
            if hasattr(order, "_pmk_ms_push_state") and getattr(order, "pmk_ms_id", False):
                order._pmk_ms_push_state("Постоплата")
            order.message_post(body=_("Заказ запущен в работу по постоплате (%s).", self.env.user.name))
        return True
