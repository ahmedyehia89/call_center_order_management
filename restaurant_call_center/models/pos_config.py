# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class PosConfig(models.Model):
    _inherit = 'pos.config'

    is_call_center_register = fields.Boolean(string='Receives Call Center Orders')
    call_center_branch_id = fields.Many2one('call.center.branch', string='Call Center Branch',
                                            ondelete='set null', index=True)
    call_center_channel = fields.Selection([
        ('both', 'Delivery & Pickup'), ('delivery', 'Delivery only'), ('pickup', 'Pickup only'),
    ], string='Call Center Channel', default='both')

    @api.onchange('is_call_center_register')
    def _onchange_is_call_center_register(self):
        if not self.is_call_center_register:
            self.call_center_branch_id = False
            self.call_center_channel = 'both'

    def write(self, vals):
        if vals.get('is_call_center_register') is False:
            vals = dict(vals, call_center_branch_id=False, call_center_channel='both')
        return super().write(vals)

    @api.constrains('is_call_center_register', 'call_center_branch_id')
    def _check_call_center_branch(self):
        for rec in self:
            if rec.is_call_center_register and not rec.call_center_branch_id:
                raise ValidationError(_('Select the call center branch served by the register "%s".', rec.name))
