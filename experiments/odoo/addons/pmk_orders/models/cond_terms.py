# -*- coding: utf-8 -*-
"""Справочники условий оплаты и условий доставки для счетов покупателям."""
from odoo import fields, models


class PmkPaymentCondition(models.Model):
    _name = "pmk.payment.condition"
    _description = "Условия оплаты (справочник)"
    _order = "sequence, id"

    name = fields.Char("Условие оплаты", required=True)
    sequence = fields.Integer("Порядок", default=10)
    active = fields.Boolean("Активно", default=True)


class PmkDeliveryCondition(models.Model):
    _name = "pmk.delivery.condition"
    _description = "Условия доставки (справочник)"
    _order = "sequence, id"

    name = fields.Char("Условие доставки", required=True)
    sequence = fields.Integer("Порядок", default=10)
    active = fields.Boolean("Активно", default=True)
