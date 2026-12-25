# -*- coding: utf-8 -*-
from odoo import _, api, models
from odoo.exceptions import ValidationError


class IrConfigParameter(models.Model):
    _inherit = 'ir.config_parameter'

    @api.constrains('key', 'value')
    def _check_call_center_parameters(self):
        for rec in self:
            key = rec.key or ''
            if key.startswith('call_center.sla_hours_'):
                try:
                    value = float(rec.value)
                except (TypeError, ValueError):
                    raise ValidationError(_('%s must be a number of hours.', key))
                if value <= 0:
                    raise ValidationError(_('%s must be positive.', key))
