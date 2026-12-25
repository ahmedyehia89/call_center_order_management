# -*- coding: utf-8 -*-
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

PBKDF2_ROUNDS = 200000
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 10


class CallCenterAgent(models.Model):
    _name = 'call.center.agent'
    _description = 'Call Center Employee'
    _inherit = ['call.center.bus.mixin']
    _order = 'name'

    name = fields.Char(string='Employee', required=True)
    user_id = fields.Many2one('res.users', string='Shared Login', required=True,
                              default=lambda self: self.env.user, index=True,
                              help='The shared Odoo account this employee signs in with.')
    branch_ids = fields.Many2many('call.center.branch', 'call_center_agent_branch_rel', 'agent_id', 'branch_id',
                                  string='Allowed Branches',
                                  help='Empty = the employee may take orders for every branch.')
    code_hash = fields.Char(string='Code Hash', readonly=True, copy=False, groups='base.group_system')
    code_salt = fields.Char(string='Code Salt', readonly=True, copy=False, groups='base.group_system')
    has_code = fields.Boolean(string='Code Set', compute='_compute_has_code')
    failed_attempts = fields.Integer(string='Failed Attempts', readonly=True, copy=False,
                                     groups='restaurant_call_center.group_call_center_manager')
    locked_until = fields.Datetime(string='Locked Until', readonly=True, copy=False,
                                   groups='restaurant_call_center.group_call_center_manager')
    is_locked = fields.Boolean(string='Locked', compute='_compute_is_locked')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda self: self.env.company)

    @api.depends_context('uid')
    def _compute_has_code(self):
        for rec in self:
            rec.has_code = bool(rec.sudo().code_hash)

    def _compute_is_locked(self):
        now = fields.Datetime.now()
        for rec in self:
            locked = rec.sudo().locked_until
            rec.is_locked = bool(locked and locked > now)

    # ------------------------------------------------------------------
    # Code handling - the code itself is never stored, logged or returned
    # ------------------------------------------------------------------
    @staticmethod
    def _hash_code(code, salt):
        return hashlib.pbkdf2_hmac('sha256', code.encode('utf-8'), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()

    def set_code(self, code):
        code = (code or '').strip()
        if not re.fullmatch(r'\d{4,8}', code):
            raise UserError(_('The code must be 4 to 8 digits.'))
        for rec in self.sudo():
            salt = secrets.token_hex(16)
            rec.write({'code_salt': salt, 'code_hash': self._hash_code(code, salt),
                       'failed_attempts': 0, 'locked_until': False})
        return True

    def check_code(self, code):
        """Constant-time check. Updates the lockout counters; returns True/False."""
        self.ensure_one()
        agent = self.sudo()
        now = fields.Datetime.now()
        if agent.locked_until and agent.locked_until > now:
            return False
        ok = False
        if agent.code_hash and agent.code_salt and re.fullmatch(r'\d{4,8}', code or ''):
            candidate = self._hash_code(code, agent.code_salt)
            ok = hmac.compare_digest(candidate, agent.code_hash)
        if ok:
            agent.write({'failed_attempts': 0, 'locked_until': False})
            return True
        attempts = agent.failed_attempts + 1
        vals = {'failed_attempts': attempts}
        if attempts >= MAX_FAILED_ATTEMPTS:
            vals.update(failed_attempts=0, locked_until=now + timedelta(minutes=LOCK_MINUTES))
        agent.write(vals)
        return False

    def action_set_code(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Set Code'),
            'res_model': 'call.center.agent.code.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_agent_id': self.id},
        }

    def action_unlock(self):
        self.sudo().write({'failed_attempts': 0, 'locked_until': False})
        return True

    def allowed_branches(self):
        self.ensure_one()
        branches = self.branch_ids
        return branches or self.env['call.center.branch'].search([('company_id', '=', self.company_id.id)])


class CallCenterAgentSession(models.Model):
    _name = 'call.center.agent.session'
    _description = 'Call Center Working Session'
    _inherit = ['call.center.bus.mixin']
    _order = 'start_datetime desc, id desc'

    agent_id = fields.Many2one('call.center.agent', string='Employee', required=True, index=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', string='Shared Login', required=True, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True)
    state = fields.Selection([('open', 'Open'), ('closed', 'Closed')], string='Status',
                             default='open', required=True, index=True)
    start_datetime = fields.Datetime(string='Started', default=fields.Datetime.now, required=True)
    end_datetime = fields.Datetime(string='Ended')
    token = fields.Char(string='Token', index=True, copy=False, groups='base.group_system')
    last_activity = fields.Datetime(string='Last Activity', default=fields.Datetime.now)

    # ------------------------------------------------------------------
    @api.model
    def _generic_failure(self):
        return {'ok': False, 'message': _('Invalid employee or code, or the employee is temporarily locked.')}

    @api.model
    def console_lock_info(self):
        """Employees of the signed-in shared login, for the lock screen."""
        self._console_check()
        agents = self.env['call.center.agent'].sudo().search(
            [('user_id', '=', self.env.uid), ('company_id', 'in', self.env.companies.ids)])
        return [{'id': a.id, 'name': a.name} for a in agents if a.code_hash]

    # ------------------------------------------------------------------
    # Per-user throttle (independent of the employee, so nobody can lock a colleague out in bulk)
    # ------------------------------------------------------------------
    @api.model
    def _throttle_key(self):
        return 'call_center.unlock_failures.%s' % self.env.uid

    @api.model
    def _throttle_state(self):
        raw = self.env['ir.config_parameter'].sudo().get_str(self._throttle_key(), '')
        try:
            state = json.loads(raw) if raw else {}
        except ValueError:
            state = {}
        return {'fails': [float(t) for t in state.get('fails', [])], 'blocked_until': float(state.get('blocked_until', 0))}

    @api.model
    def _throttle_save(self, state):
        self.env['ir.config_parameter'].sudo().set_str(self._throttle_key(), json.dumps(state))

    @api.model
    def _throttle_limits(self):
        params = self.env['ir.config_parameter'].sudo()
        return (max(params.get_int('call_center.unlock_max_failures_per_user', 15), 1),
                max(params.get_int('call_center.unlock_window_minutes', 5), 1))

    @api.model
    def _throttle_blocked(self):
        state = self._throttle_state()
        if state['blocked_until'] > time.time():
            _logger.warning('Call center unlock refused for user %s (%s): throttled after %s failed attempts',
                            self.env.uid, self.env.user.login, len(state['fails']))
            return True
        return False

    @api.model
    def _throttle_register_failure(self):
        max_failures, window = self._throttle_limits()
        now = time.time()
        state = self._throttle_state()
        state['fails'] = [t for t in state['fails'] if t > now - window * 60] + [now]
        if len(state['fails']) >= max_failures:
            state['blocked_until'] = now + window * 60
            _logger.warning('Call center unlock throttled for user %s (%s): %s failed attempts in %s minutes',
                            self.env.uid, self.env.user.login, len(state['fails']), window)
        self._throttle_save(state)

    @api.model
    def console_unlock(self, agent_id, code):
        """Open a working session. Never reveals whether the employee, the code or the throttle refused."""
        self._console_check()
        if self._throttle_blocked():
            return self._generic_failure()
        agent = self.env['call.center.agent'].sudo().browse(int(agent_id or 0)).exists()
        if not agent or agent.user_id.id != self.env.uid or not agent.active \
                or agent.company_id not in self.env.companies:
            self._throttle_register_failure()
            return self._generic_failure()
        if not agent.check_code(code):
            self._throttle_register_failure()
            return self._generic_failure()
        session = self.sudo().create({
            'agent_id': agent.id,
            'user_id': self.env.uid,
            'company_id': agent.company_id.id,
            'token': secrets.token_urlsafe(32),
        })
        return {
            'ok': True,
            'token': session.token,
            'agent': {'id': agent.id, 'name': agent.name},
            'start': fields.Datetime.to_string(session.start_datetime),
            'branch_ids': agent.allowed_branches().ids,
        }

    @api.model
    def _validate_token(self, token, touch=True):
        error = AccessError(_('Your console session is not open or has expired. Enter your code again.'))
        if not token or not isinstance(token, str):
            raise error
        session = self.sudo().search([('token', '=', token), ('state', '=', 'open'),
                                      ('user_id', '=', self.env.uid)], limit=1)
        if not session:
            raise error
        if touch:
            session.last_activity = fields.Datetime.now()
        return session

    @api.model
    def console_end_session(self, token):
        session = self._validate_token(token, touch=False)
        session.write({'state': 'closed', 'end_datetime': fields.Datetime.now(), 'token': False})
        return True

    @api.model
    def _cron_close_idle(self):
        hours = self.env['ir.config_parameter'].sudo().get_int('call_center.agent_session_idle_hours', 8)
        limit = fields.Datetime.now() - timedelta(hours=max(hours, 1))
        idle = self.sudo().search([('state', '=', 'open'), ('last_activity', '<', limit)])
        idle.write({'state': 'closed', 'end_datetime': fields.Datetime.now(), 'token': False})
        return len(idle)
