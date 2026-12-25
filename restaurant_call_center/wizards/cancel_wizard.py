# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


class CallCenterCancelWizard(models.TransientModel):
    _name = 'call.center.cancel.wizard'
    _description = 'Cancel Call Center Order'

    order_id = fields.Many2one('call.center.order', string='Order', required=True, readonly=True)
    reason_id = fields.Many2one('call.center.cancel.reason', string='Reason', required=True,
                                domain="[('side', 'in', ('both', side))]")
    side = fields.Selection([('call_center', 'Call Center'), ('branch', 'Branch')], compute='_compute_side')
    note = fields.Text(string='Additional Notes', required=True)

    def _compute_side(self):
        for rec in self:
            rec.side = rec.order_id._cancel_side() or 'call_center'

    def action_confirm(self):
        self.ensure_one()
        if not (self.note or '').strip():
            raise UserError(_('Additional notes are mandatory to cancel an order.'))
        self.order_id._do_cancel(self.reason_id, self.note.strip())
        return {'type': 'ir.actions.act_window_close'}
