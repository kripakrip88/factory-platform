# -*- coding: utf-8 -*-
"""Реестр договоров с контрагентами (Справочники → Договоры) и компактный формат р/с в шапке счёта."""
import re

from odoo import api, fields, models, _
from odoo.tools import html2plaintext, plaintext2html


_BANK_NOISE_RE = re.compile(
    r"(?:московский|хабаровский|дальневосточный|сибирский|северо-западный|уральский)?\s*"
    r"(?:филиал|ф-л)?\s*(?:ао|пао|ооо|оао|кб|акб|нко|банка)?\s*",
    re.IGNORECASE,
)


def _short_bank_name(raw_name):
    """Укоротить длинное название банка до читаемого:
    'Московский филиал АО КБ «Модульбанк»' → 'Модульбанк'."""
    text = (raw_name or "").strip()
    if not text:
        return ""
    m = re.search(r"[«\"]([^»\"]+)[»\"]", text)
    if m and len(m.group(1).strip()) >= 3:
        return m.group(1).strip()
    cleaned = _BANK_NOISE_RE.sub("", text).strip(" -–—,.")
    return (cleaned or text)[:22]


class PmkContract(models.Model):
    _name = "pmk.contract"
    _description = "Договор с контрагентом"
    _inherit = ["mail.thread"]
    _order = "date desc, id desc"

    name = fields.Char("Номер договора", required=True, tracking=True)
    date = fields.Date("Дата договора", default=fields.Date.context_today, tracking=True)
    date_end = fields.Date("Действует до", tracking=True)
    partner_id = fields.Many2one(
        "res.partner", "Контрагент", required=True, index=True,
        ondelete="restrict", tracking=True,
    )
    org_id = fields.Many2one(
        "pmk.org", "Наша организация", index=True,
        ondelete="set null", tracking=True,
    )
    state = fields.Selection(
        [("active", "Действует"), ("closed", "Закрыт")],
        "Статус", default="active", required=True, index=True, tracking=True,
    )
    payment_note = fields.Char(
        "Условия оплаты по умолчанию",
        help="Подставится в счёт при выборе этого договора (например: «100% предоплата»).",
    )
    payment_term_id = fields.Many2one(
        "account.payment.term", "Срок оплаты по умолчанию",
        help="Подставится в счёт при выборе этого договора.",
    )
    note = fields.Text("Примечание")
    active = fields.Boolean("Активен", default=True)

    @api.depends("name", "date")
    def _compute_display_name(self):
        for rec in self:
            num = (rec.name or "").strip() or _("Без номера")
            if rec.date:
                rec.display_name = f"{num} от {rec.date.strftime('%d.%m.%Y')}"
            else:
                rec.display_name = num


class ResPartnerBankShort(models.Model):
    _inherit = "res.partner.bank"

    @api.depends("acc_number", "bank_id", "bank_id.name")
    def _compute_display_name(self):
        if not self.env.context.get("pmk_bank_short"):
            return super()._compute_display_name()
        for bank in self:
            digits = re.sub(r"\D+", "", bank.acc_number or "")
            tail = f"••{digits[-4:]}" if len(digits) >= 4 else (bank.acc_number or "")
            bname = _short_bank_name(bank.bank_id.name if bank.bank_id else "")
            bank.display_name = f"{tail} {bname}".strip() or (bank.acc_number or "")


class SaleOrderContract(models.Model):
    _inherit = "sale.order"

    pmk_contract_id = fields.Many2one(
        "pmk.contract", "Договор",
        ondelete="set null", index=True, tracking=True,
        help="Договор из реестра «Справочники → Договоры». Подставляется автоматически при выборе контрагента.",
    )
    pmk_note_plain = fields.Text(
        "Прочие условия",
        compute="_compute_pmk_note_plain",
        inverse="_inverse_pmk_note_plain",
        help="Простой текст без редактора и вложений; синхронизируется с полем note для печати.",
    )

    @api.depends("note")
    def _compute_pmk_note_plain(self):
        for order in self:
            order.pmk_note_plain = (html2plaintext(order.note or "") or "").strip() if order.note else ""

    def _inverse_pmk_note_plain(self):
        for order in self:
            txt = (order.pmk_note_plain or "").strip()
            order.note = plaintext2html(txt) if txt else False

    def _pmk_find_default_contract(self, partner, org=None):
        if not partner:
            return self.env["pmk.contract"]
        commercial = partner.commercial_partner_id or partner
        Contract = self.env["pmk.contract"].sudo()
        base_domain = [
            ("state", "=", "active"),
            ("partner_id", "in", list({partner.id, commercial.id})),
        ]
        if org:
            rec = Contract.search(base_domain + [("org_id", "=", org.id)], order="date desc, id desc", limit=1)
            if rec:
                return rec
        return Contract.search(base_domain, order="date desc, id desc", limit=1)

    def _pmk_apply_contract_defaults(self, contract):
        if not contract:
            return
        if contract.payment_note and not self.pmk_payment_note:
            self.pmk_payment_note = contract.payment_note
        if contract.payment_term_id and not self.payment_term_id:
            self.payment_term_id = contract.payment_term_id
        if "pmk_ms_contract" in self._fields:
            self.pmk_ms_contract = contract.display_name

    @api.onchange("partner_id", "pmk_org_id")
    def _onchange_pmk_partner_auto_contract(self):
        if not self.partner_id:
            self.pmk_contract_id = False
            return
        commercial = self.partner_id.commercial_partner_id or self.partner_id
        # Если уже выбран договор этого же контрагента (и нашей организации) — оставляем
        if self.pmk_contract_id:
            c_comm = self.pmk_contract_id.partner_id.commercial_partner_id or self.pmk_contract_id.partner_id
            if c_comm == commercial and (not self.pmk_org_id or not self.pmk_contract_id.org_id or self.pmk_contract_id.org_id == self.pmk_org_id):
                return
        found = self._pmk_find_default_contract(self.partner_id, self.pmk_org_id)
        self.pmk_contract_id = found
        if found:
            self._pmk_apply_contract_defaults(found)

    @api.onchange("pmk_contract_id")
    def _onchange_pmk_contract_id(self):
        if self.pmk_contract_id:
            self._pmk_apply_contract_defaults(self.pmk_contract_id)
        elif "pmk_ms_contract" in self._fields:
            self.pmk_ms_contract = False
