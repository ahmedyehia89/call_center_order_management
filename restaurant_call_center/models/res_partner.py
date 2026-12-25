# -*- coding: utf-8 -*-
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    call_center_alt_phone = fields.Char(string='Alternative Phone')
    call_center_note = fields.Text(string='Call Center Notes')
    call_center_order_ids = fields.One2many('call.center.order', 'partner_id', string='Call Center Orders')
    call_center_order_count = fields.Integer(compute='_compute_call_center_counts')
    call_center_complaint_count = fields.Integer(compute='_compute_call_center_counts')

    def _compute_call_center_counts(self):
        Order = self.env['call.center.order'].sudo()
        Complaint = self.env['call.center.complaint'].sudo()
        for rec in self:
            rec.call_center_order_count = Order.search_count([('partner_id', '=', rec.id), ('state', '!=', 'draft')])
            rec.call_center_complaint_count = Complaint.search_count([('partner_id', '=', rec.id)])

    def _cc_geolocate(self):
        """Locate partners whose address is not located yet or changed since the last location.

        ``_is_geolocalized`` (res.partner in base, refined by base_geolocalize) is false while
        ``should_be_geolocalized`` is set, which base_geolocalize does when an address field changes.
        Best effort: a geocoder that is down (network, provider, missing key) must never block a customer
        save or an order, so every failure is logged with the partner id and the call returns.
        """
        for partner in self:
            if partner._is_geolocalized():
                continue
            failed = False
            try:
                with self.env.cr.savepoint():
                    partner.sudo().with_context(force_geo_localize=True).geo_localize()
            except Exception as exc:  # noqa: BLE001 - network/provider/config: logged below, never blocks
                failed = True
                _logger.warning('Geolocation of partner %s (%s) failed: %s', partner.id, partner.display_name, exc,
                                exc_info=True)
            if failed and partner.should_be_geolocalized:
                # the provider did not answer: never keep the coordinates of the previous address
                partner.sudo().write({'partner_latitude': False, 'partner_longitude': False})
            if not partner.partner_latitude and not partner.partner_longitude:
                _logger.warning('No geolocation match for partner %s (%s)', partner.id, partner.display_name)

    def _last_call_center_order(self):
        self.ensure_one()
        Order = self.env['call.center.order']
        order = Order.search([('partner_id', '=', self.id), ('state', 'not in', ('draft', 'cancelled'))],
                             order='id desc', limit=1)
        return order or Order.search([('partner_id', '=', self.id), ('state', '=', 'cancelled')],
                                     order='id desc', limit=1)

    def action_repeat_last_order(self):
        self.ensure_one()
        last = self._last_call_center_order()
        if not last:
            raise UserError(_('This customer has no previous orders.'))
        return last.action_reorder()

    def action_view_call_center_orders(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Call Center Orders'),
            'res_model': 'call.center.order', 'view_mode': 'list,form',
            'domain': [('partner_id', '=', self.id)], 'context': {'default_partner_id': self.id},
        }

    def action_view_call_center_complaints(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Complaints'),
            'res_model': 'call.center.complaint', 'view_mode': 'list,kanban,form',
            'domain': [('partner_id', '=', self.id)], 'context': {'default_partner_id': self.id},
        }
