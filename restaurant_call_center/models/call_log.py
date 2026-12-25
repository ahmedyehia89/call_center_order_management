# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .mixin import GROUP_MANAGER


class CallCenterCall(models.Model):
    _name = 'call.center.call'
    _description = 'Call Center Call'
    _inherit = ['call.center.bus.mixin']
    _order = 'start_datetime desc, id desc'

    name = fields.Char(string='Reference', default='/', copy=False, readonly=True)
    phone = fields.Char(string='Caller Number', index=True)
    partner_id = fields.Many2one('res.partner', string='Customer', index=True)
    agent_id = fields.Many2one('res.users', string='Agent', index=True,
                               help='Technical audit field: the (shared) Odoo login.')
    cc_agent_id = fields.Many2one('call.center.agent', string='Employee', index=True, readonly=True,
                                  help='The employee who handled the call, taken from the console session.')
    agent_session_id = fields.Many2one('call.center.agent.session', string='Working Session',
                                       index=True, readonly=True, ondelete='set null')
    employee_id = fields.Many2one('hr.employee', string='Agent Employee', compute='_compute_employee_id', store=True)
    start_datetime = fields.Datetime(string='Started', default=fields.Datetime.now)
    end_datetime = fields.Datetime(string='Ended')
    duration_minutes = fields.Float(string='Handling Time (min)', compute='_compute_duration', store=True,
                                    aggregator='avg')
    state = fields.Selection([
        ('ringing', 'Ringing'),
        ('in_progress', 'In Progress'),
        ('done', 'Done'),
        ('missed', 'Missed'),
        ('auto_closed', 'Auto-closed'),
    ], string='Status', default='in_progress', required=True, index=True)
    outcome = fields.Selection([
        ('order', 'Order Taken'),
        ('inquiry', 'Inquiry'),
        ('complaint', 'Complaint'),
        ('no_order', 'No Order'),
        ('wrong', 'Wrong Number'),
        ('abandoned', 'Not Ended by the Agent'),
    ], string='Outcome')
    source = fields.Selection([
        ('console', 'Agent Console'),
        ('webhook', 'Caller-ID Webhook'),
        ('manual', 'Manual'),
    ], string='Source', default='manual')
    external_ref = fields.Char(string='External Call ID')
    webhook_key = fields.Char(string='Webhook Rate Key', index=True, readonly=True, copy=False,
                              help='Rate-limit bucket of a webhook call: the agent_login of the request when '
                                   'present, otherwise the remote address (64 characters at most).')
    order_ids = fields.One2many('call.center.order', 'call_id', string='Orders')
    order_count = fields.Integer(compute='_compute_order_count', string='Order Count')
    converted_rate = fields.Float(
        string='Conversion (%)', compute='_compute_converted', store=True, aggregator='avg',
        help='Per call: 100 when the call produced at least one confirmed order, otherwise 0. '
             'It is a per-call flag, so its average over a set of calls is the conversion rate in percent.')
    company_id = fields.Many2one('res.company', string='Company', default=lambda self: self.env.company)
    note = fields.Text(string='Notes')

    @api.depends('agent_id')
    def _compute_employee_id(self):
        for rec in self:
            rec.employee_id = self.env['hr.employee'].sudo().search(
                [('user_id', '=', rec.agent_id.id)], limit=1) if rec.agent_id else False

    @api.depends('start_datetime', 'end_datetime')
    def _compute_duration(self):
        for rec in self:
            if rec.start_datetime and rec.end_datetime and rec.state != 'auto_closed':
                rec.duration_minutes = (rec.end_datetime - rec.start_datetime).total_seconds() / 60.0
            else:
                rec.duration_minutes = 0.0

    @api.depends('order_ids.state')
    def _compute_converted(self):
        for rec in self:
            rec.converted_rate = 100.0 if rec.order_ids.filtered(lambda o: o.state != 'draft') else 0.0

    @api.depends('order_ids')
    def _compute_order_count(self):
        for rec in self:
            rec.order_count = len(rec.order_ids)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('call.center.call') or '/'
        return super().create(vals_list)

    def action_end_call(self):
        self.write({'state': 'done', 'end_datetime': fields.Datetime.now()})

    # ------------------------------------------------------------------
    # Console API
    # ------------------------------------------------------------------
    @api.model
    def console_start_call(self, token, phone='', partner_id=False, call_id=False):
        session = self._console_session(token)
        vals = {
            'phone': phone or False,
            'partner_id': partner_id or False,
            'agent_id': self.env.uid,
            'cc_agent_id': session.agent_id.id,
            'agent_session_id': session.id,
            'state': 'in_progress',
        }
        if call_id:
            call = self.browse(int(call_id)).exists()
            if call and call.state in ('ringing', 'in_progress'):
                call.sudo().write(dict(vals, start_datetime=fields.Datetime.now()))
                return call.id
        vals['source'] = 'console'
        return self.create(vals).id

    @api.model
    def console_end_call(self, token, call_id, outcome=False, note=''):
        session = self._console_session(token)
        call = self.browse(int(call_id)).exists()
        if not call or call.agent_session_id != session:
            raise UserError(_('Call not found.'))
        if not outcome:
            outcome = 'order' if call.order_ids.filtered(lambda o: o.state != 'draft') else 'no_order'
        call.write({'state': 'done', 'end_datetime': fields.Datetime.now(),
                    'outcome': outcome, 'note': note or call.note})
        return True

    @api.model
    def _cron_sweep_calls(self):
        """Mark unanswered ringing calls as missed and close calls left in progress."""
        params = self.env['ir.config_parameter'].sudo()
        now = fields.Datetime.now()
        missed_minutes = max(params.get_int('call_center.missed_call_minutes', 5), 1)
        stale_hours = max(params.get_int('call_center.stale_call_hours', 12), 1)
        ringing = self.sudo().search([('state', '=', 'ringing'),
                                      ('start_datetime', '<', now - timedelta(minutes=missed_minutes))])
        ringing.write({'state': 'missed', 'end_datetime': now})
        stale = self.sudo().search([('state', '=', 'in_progress'),
                                    ('start_datetime', '<', now - timedelta(hours=stale_hours))])
        stale.write({'state': 'auto_closed', 'end_datetime': now, 'outcome': 'abandoned'})
        return len(ringing), len(stale)

    # ------------------------------------------------------------------
    # Supervisor dashboard
    # ------------------------------------------------------------------
    @api.model
    def get_dashboard_data(self, days=30):
        user = self.env.user
        if not self._cc_user_in_group(user, GROUP_MANAGER):
            raise AccessError(_('The supervisor dashboard is reserved for Call Center managers.'))
        days = max(1, min(int(days or 30), 365))
        since = fields.Datetime.now() - timedelta(days=days)
        calls = self.search([('start_datetime', '>=', since)])
        orders = self.env['call.center.order'].search([('date_order', '>=', since), ('state', '!=', 'draft')])
        complaints = self.env['call.center.complaint'].search([('date_opened', '>=', since)])
        done_calls = calls.filtered(lambda c: c.state == 'done')

        agents = {}
        for call in calls:
            if call.cc_agent_id:
                key, label = ('e', call.cc_agent_id.id), call.cc_agent_id.name
            else:
                key, label = ('u', call.agent_id.id or 0), call.agent_id.name or _('Unassigned')
            row = agents.setdefault(key, {'name': label, 'calls': 0, 'minutes': 0.0, 'converted': 0, 'done': 0})
            row['calls'] += 1
            if call.state == 'done':
                row['done'] += 1
                row['minutes'] += call.duration_minutes
            if call.converted_rate:
                row['converted'] += 1
        agent_rows = []
        for row in sorted(agents.values(), key=lambda r: -r['calls']):
            agent_rows.append({
                'name': row['name'], 'calls': row['calls'],
                'avg_minutes': round(row['minutes'] / row['done'], 1) if row['done'] else 0.0,
                'conversion': round(100.0 * row['converted'] / row['calls'], 1) if row['calls'] else 0.0,
            })

        branches = {}
        for order in orders:
            row = branches.setdefault(order.branch_id.id or 0, {
                'name': order.branch_id.name or _('No branch'), 'orders': 0, 'cancelled': 0, 'amount': 0.0})
            row['orders'] += 1
            if order.state == 'cancelled':
                row['cancelled'] += 1
            else:
                row['amount'] += order.amount_total
        branch_rows = sorted(branches.values(), key=lambda r: -r['orders'])
        for row in branch_rows:
            row['amount'] = round(row['amount'], 2)

        state_labels = dict(self.env['call.center.complaint']._fields['state'].selection)
        by_state = {key: 0 for key in state_labels}
        for complaint in complaints:
            by_state[complaint.state] = by_state.get(complaint.state, 0) + 1
        open_complaints = self.env['call.center.complaint'].search([('state', 'in', ('new', 'in_progress'))])
        closed_unresolved = complaints.filtered('closed_without_resolution')

        converted = len(calls.filtered(lambda c: c.converted_rate))
        return {
            'days': days,
            'kpis': {
                'calls': len(calls),
                'answered': len(done_calls),
                'avg_minutes': round(sum(done_calls.mapped('duration_minutes')) / len(done_calls), 1) if done_calls else 0.0,
                'orders': len(orders.filtered(lambda o: o.state != 'cancelled')),
                'cancelled': len(orders.filtered(lambda o: o.state == 'cancelled')),
                'conversion': round(100.0 * converted / len(calls), 1) if calls else 0.0,
                'open_complaints': len(open_complaints),
                'sla_breached': len(open_complaints.filtered(lambda c: c.sla_state == 'breached')),
                'closed_without_resolution': len(closed_unresolved),
            },
            'agents': agent_rows,
            'branches': branch_rows,
            'complaints': [{'key': k, 'label': state_labels[k], 'count': by_state.get(k, 0)} for k in state_labels],
        }
