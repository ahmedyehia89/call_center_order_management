# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class CallCenterPaymentWizard(models.TransientModel):
    _name = 'call.center.payment.wizard'
    _description = 'Take POS Payment'

    order_id = fields.Many2one('call.center.order', string='Call Center Order', required=True, readonly=True)
    pos_order_id = fields.Many2one('pos.order', string='POS Order', required=True, readonly=True)
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    currency_id = fields.Many2one(related='order_id.currency_id')
    payment_method_id = fields.Many2one('pos.payment.method', string='Payment Method', required=True,
                                        domain="[('id', 'in', available_method_ids)]")
    available_method_ids = fields.Many2many('pos.payment.method', compute='_compute_available_methods')
    note = fields.Text(string='Note')
    warning = fields.Char(string='Warning', readonly=True, default=lambda self:
                          _('No cash drawer opens from the back end. The drawer must be handled at the register.'
                            ' The register accounting entries are created when the session closes.'))

    @api.depends('pos_order_id')
    def _compute_available_methods(self):
        for wizard in self:
            wizard.available_method_ids = wizard.pos_order_id.config_id.payment_method_ids

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        order = self.env['call.center.order'].browse(vals.get('order_id') or self.env.context.get('active_id'))
        if order.pos_order_id:
            vals['order_id'] = order.id
            vals['pos_order_id'] = order.pos_order_id.id
            vals['amount'] = order.pos_order_id.amount_total - order.pos_order_id.amount_paid
        return vals

    def action_confirm(self):
        self.ensure_one()
        pos_order = self.pos_order_id
        if pos_order.state != 'draft':
            raise UserError(_('The order is already paid or cancelled'))
        if not pos_order.session_id or pos_order.session_id.state != 'opened':
            raise UserError(_('The register session is closed. Open it or take the payment at the register'))
        available = pos_order.config_id.payment_method_ids
        if not self.payment_method_id or self.payment_method_id not in available:
            raise UserError(_('This payment method is not available on the POS register'))
        due = pos_order.amount_total - pos_order.amount_paid
        if self.amount <= 0:
            raise UserError(_('The payment amount must be positive'))
        if self.amount > due:
            raise UserError(_('The payment amount exceeds the amount still due'))
        pos_order.add_payment({
            'pos_order_id': pos_order.id,
            'amount': self.amount,
            'payment_method_id': self.payment_method_id.id,
            'payment_date': fields.Datetime.now(),
        })
        if pos_order.amount_paid >= pos_order.amount_total:
            pos_order.action_pos_order_paid()
        line = _('Payment taken by %(user)s: %(amount)s with %(method)s on POS order %(pos)s.',
                 user=self.env.user.name, amount=self.currency_id.format(self.amount),
                 method=self.payment_method_id.name, pos=pos_order.display_name)
        drawer = _('No cash drawer opens from the back end; the drawer must be handled at the register.')
        self.order_id.message_post(body='%s %s' % (line, drawer),
                                   subject=_('Payment'))
        return {'type': 'ir.actions.act_window_close'}
