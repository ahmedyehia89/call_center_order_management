# -*- coding: utf-8 -*-
from odoo import _, fields, models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    call_center_order_id = fields.Many2one('call.center.order', string='Call Center Order', copy=False,
                                           ondelete='set null', index=True)
    cc_name = fields.Char(related='call_center_order_id.name', string='Call Center Ref')
    cc_order_type = fields.Selection(related='call_center_order_id.order_type', string='Call Center Type')
    cc_internal_note = fields.Text(related='call_center_order_id.internal_note', string='CC Internal Note')
    cc_customer_note = fields.Text(related='call_center_order_id.customer_note', string='CC Customer Note')
    cc_payment_method_id = fields.Many2one(related='call_center_order_id.expected_payment_method_id',
                                           string='Expected Payment (taken at the register)')
    cc_is_scheduled = fields.Boolean(related='call_center_order_id.is_scheduled', string='CC Scheduled')
    cc_scheduled_datetime = fields.Datetime(related='call_center_order_id.scheduled_datetime',
                                            string='CC Scheduled For')
    cc_courier_name = fields.Char(related='call_center_order_id.courier_name', string='CC Courier')
    cc_courier_phone = fields.Char(related='call_center_order_id.courier_phone', string='CC Courier Phone')
    cc_delivery_address = fields.Text(related='call_center_order_id.delivery_address', string='CC Address')
    cc_state = fields.Selection(related='call_center_order_id.state', string='CC Status')

    def write(self, vals):
        res = super().write(vals)
        if vals.get('state') == 'cancel' and not self.env.context.get('cc_skip_sync'):
            self.env['call.center.order'].sudo()._sync_cancel_from_pos(self.filtered('call_center_order_id'))
        return res

    def unlink(self):
        # The call-center order survives the deletion (product decision) but never as a lie: unless it is
        # already finished, it goes back to "failed" so the agent sees it and can send it again.
        for pos_order in self.filtered('call_center_order_id'):
            cc_order = pos_order.call_center_order_id.sudo()
            if cc_order.state in ('cancelled', 'delivered'):
                cc_order.message_post(body=_('POS order %(pos)s was deleted by %(user)s.',
                                             pos=pos_order.display_name, user=self.env.user.name))
                continue
            message = _('The POS order %(pos)s was deleted by %(user)s. Send the order again.',
                        pos=pos_order.display_name, user=self.env.user.name)
            cc_order.with_context(cc_internal=True).write({
                'push_state': 'failed',
                'push_error': message,
                'pos_config_id': False,
                'pos_session_id': False,
                'pos_order_id': False,
                'queue_reason': False,
            })
            cc_order.message_post(body=message)
        return super().unlink()

    def action_open_call_center_order(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'call.center.order',
                'res_id': self.call_center_order_id.id, 'view_mode': 'form'}

    def action_call_center_cancel(self):
        self.ensure_one()
        return self.call_center_order_id.action_cancel()
