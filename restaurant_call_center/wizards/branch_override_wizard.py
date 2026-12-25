# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


class CallCenterBranchOverrideWizard(models.TransientModel):
    _name = 'call.center.branch.override.wizard'
    _description = 'Override Routed Branch'

    order_id = fields.Many2one('call.center.order', string='Order', required=True, readonly=True)
    current_branch_id = fields.Many2one(related='order_id.branch_id', string='Current Branch')
    suggested_branch_id = fields.Many2one(related='order_id.suggested_branch_id', string='Suggested Branch')
    branch_id = fields.Many2one('call.center.branch', string='New Branch', required=True)
    reason = fields.Char(string='Reason', required=True)

    def action_apply(self):
        self.ensure_one()
        order = self.order_id
        if not (self.reason or '').strip():
            raise UserError(_('The override reason is mandatory.'))
        if order.pos_order_id:
            raise UserError(_('The order was already sent to a POS. Cancel it and create a new one.'))
        old = order.branch_id
        order.write({
            'suggested_branch_id': order.suggested_branch_id.id or old.id,
            'branch_id': self.branch_id.id,
            'override_reason': self.reason.strip(),
        })
        if order.expected_payment_method_id and \
                order.expected_payment_method_id not in order._get_available_payment_methods():
            order.expected_payment_method_id = False
        order.message_post(body=_('Branch changed from %(old)s to %(new)s. Reason: %(reason)s',
                                  old=old.name or '-', new=self.branch_id.name, reason=self.reason))
        if order.state == 'taken':
            order.push_state = 'not_pushed' if order.push_state != 'queued' else 'queued'
            order._push_to_pos()
        return {'type': 'ir.actions.act_window_close'}
