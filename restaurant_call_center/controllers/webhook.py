# -*- coding: utf-8 -*-
import hmac
import json
import logging
import re
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

_logger = logging.getLogger(__name__)


class CallCenterWebhook(http.Controller):

    def _json(self, data, status=200):
        return request.make_json_response(data, status=status)

    @http.route('/call_center/webhook/incoming_call', type='http', auth='public',
                methods=['POST'], csrf=False, save_session=False)
    def incoming_call(self, **kwargs):
        env = request.env(su=True)
        expected = env['ir.config_parameter'].get_str('call_center.webhook_token', '')
        token = request.httprequest.headers.get('X-Webhook-Token') or kwargs.get('token') or ''
        if not expected or not hmac.compare_digest(str(expected), str(token)):
            return self._json({'status': 'error', 'error': 'invalid token'}, status=403)
        try:
            payload = json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            return self._json({'status': 'error', 'error': 'invalid JSON'}, status=400)
        phone = str(payload.get('phone') or payload.get('caller') or '').strip()
        if not phone:
            return self._json({'status': 'error', 'error': 'phone is required'}, status=400)

        params = env['ir.config_parameter']
        Call = env['call.center.call']
        now = fields.Datetime.now()

        # D25: a retry of the same external call id returns the existing call (no second call, no new popup)
        external = str(payload.get('call_id') or '').strip()
        window = max(params.get_int('call_center.webhook_dedupe_seconds', 120), 1)
        if external:
            existing = Call.search([('external_ref', '=', external), ('source', '=', 'webhook'),
                                    ('create_date', '>=', now - timedelta(seconds=window))], limit=1)
            if existing:
                return self._json({'status': 'ok', 'call_id': existing.id, 'customer': existing.partner_id.name or '',
                                   'known_customer': bool(existing.partner_id), 'duplicate': True})
        # rate limits: per key (agent_login, else remote address) and one global ceiling for the whole token
        key = str(payload.get('agent_login') or request.httprequest.remote_addr or 'unknown')[:64]
        per_key = max(params.get_int('call_center.webhook_rate_limit_per_minute', 60), 1)
        global_limit = max(params.get_int('call_center.webhook_rate_limit_global_per_minute', 600), 1)
        since = now - timedelta(minutes=1)
        hit = None
        if Call.search_count([('source', '=', 'webhook'), ('webhook_key', '=', key),
                              ('create_date', '>=', since)]) >= per_key:
            hit = ('per-key', per_key)
        elif Call.search_count([('source', '=', 'webhook'), ('create_date', '>=', since)]) >= global_limit:
            hit = ('global', global_limit)
        if hit:
            total = params.get_int('call_center.webhook_rejected_total', 0) + 1
            params.set_int('call_center.webhook_rejected_total', total)
            params.set_str('call_center.webhook_rejected_last', fields.Datetime.to_string(now))
            _logger.warning('Call center webhook rejected (429): %s limit of %s/min reached for key %r (total %s)',
                            hit[0], hit[1], key, total)
            return self._json({'status': 'error', 'error': 'rate limit exceeded'}, status=429)

        digits = re.sub(r'\D', '', phone)[-9:]
        partner = env['res.partner']
        if len(digits) >= 6:
            partner = partner.search([('type', '=', 'contact'), '|', ('phone', 'ilike', digits),
                                      ('call_center_alt_phone', 'ilike', digits)], limit=1)
        call = Call.create({
            'phone': phone,
            'partner_id': partner.id or False,
            'state': 'ringing',
            'source': 'webhook',
            'external_ref': external or False,
            'webhook_key': key,
            'start_datetime': now,
        })
        users, warning = None, None
        login = payload.get('agent_login')
        if login:
            users = env['res.users'].search([('login', '=', login)])
            if not users:
                # D26 decision: broadcast to every agent, answer 200 with a warning and log it
                users = None
                warning = 'unknown agent_login: the call was broadcast to all agents'
                _logger.warning('Call center webhook: unknown agent_login %r, broadcasting call %s', login, call.id)
        order_count = env['call.center.order'].search_count(
            [('partner_id', '=', partner.id), ('state', '!=', 'draft')]) if partner else 0
        message = {
            'call_id': call.id,
            'phone': phone,
            'caller_name': partner.name or payload.get('caller_name') or '',
            'partner_id': partner.id or False,
            'order_count': order_count,
        }
        env['call.center.bus.mixin']._cc_bus_send('call_center_incoming_call', message, users=users)
        response = {'status': 'ok', 'call_id': call.id, 'customer': message['caller_name'],
                    'known_customer': bool(partner)}
        if warning:
            response['warning'] = warning
        return self._json(response)
