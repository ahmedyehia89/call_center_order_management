# -*- coding: utf-8 -*-
from odoo import fields, models


class CallCenterCancelReason(models.Model):
    _name = 'call.center.cancel.reason'
    _description = 'Call Center Cancellation Reason'
    _order = 'sequence, name'

    name = fields.Char(string='Reason', required=True, translate=True)
    code = fields.Char(string='Code')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    side = fields.Selection([
        ('both', 'Call Center & Branch'),
        ('call_center', 'Call Center only'),
        ('branch', 'Branch only'),
    ], string='Available For', default='both', required=True)
    description = fields.Text(string='Description', translate=True)
