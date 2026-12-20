# -*- coding: utf-8 -*-
"""Запоминание последних коэффициентов в калькуляторах для каждого пользователя."""
from odoo import api, models


class PmkUserCoefMixin(models.AbstractModel):
    _name = "pmk.user.coef.mixin"
    _description = "Запоминание коэффициентов пользователя в калькуляторах"

    _pmk_coef_fields = ("markup_coef",)

    def _pmk_coef_param_key(self, fname):
        return "pmk.user_coef.%d.%s.%s" % (self.env.uid, self._name, fname)

    def _pmk_save_user_coefs(self, vals):
        ICP = self.env["ir.config_parameter"].sudo()
        for fname in self._pmk_coef_fields:
            if fname in vals and vals[fname] is not False and vals[fname] is not None:
                try:
                    val = float(vals[fname])
                except (TypeError, ValueError):
                    continue
                if val > 0:
                    ICP.set_param(self._pmk_coef_param_key(fname), "%.4g" % val)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        ICP = self.env["ir.config_parameter"].sudo()
        ctx = self.env.context or {}
        for fname in self._pmk_coef_fields:
            if fname in fields_list and ("default_" + fname) not in ctx:
                saved = ICP.get_param(self._pmk_coef_param_key(fname))
                if saved:
                    try:
                        val = float(saved)
                        if val > 0:
                            res[fname] = val
                    except (TypeError, ValueError):
                        pass
        return res

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._pmk_save_user_coefs(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._pmk_save_user_coefs(vals)
        return super().write(vals)
