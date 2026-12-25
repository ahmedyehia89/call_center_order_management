# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .mixin import GROUP_MANAGER

SEVERITIES = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High'), ('critical', 'Critical')]
DEFAULT_SLA_HOURS = {'low': 72, 'medium': 48, 'high': 24, 'critical': 4}


class CallCenterComplaintType(models.Model):
    _name = 'call.center.complaint.type'
    _description = 'Call Center Complaint Type'
    _order = 'sequence, id'

    name = fields.Char(string='Name', required=True, translate=True)
    code = fields.Char(string='Code', index=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    default_severity = fields.Selection(SEVERITIES, string='Default Severity')
    is_other = fields.Boolean(string='Other')

    @api.constrains('is_other')
    def _check_single_other(self):
        others = self.search([('is_other', '=', True)])
        if len(others) > 1:
            raise ValidationError(_('Only one complaint type can be marked as Other.'))


class CallCenterComplaint(models.Model):
    _name = 'call.center.complaint'
    _description = 'Call Center Complaint'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'call.center.bus.mixin']
    _order = 'id desc'

    name = fields.Char(string='Reference', default='/', copy=False, readonly=True)
    subject = fields.Char(string='Subject', required=True, tracking=True)
    description = fields.Text(string='Description')
    type_id = fields.Many2one('call.center.complaint.type', string='Complaint Type',
                              required=True, ondelete='restrict', index=True)
    order_id = fields.Many2one('call.center.order', string='Order', tracking=True, index=True)
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, tracking=True, index=True)
    branch_id = fields.Many2one('call.center.branch', string='Branch', compute='_compute_branch_id',
                                store=True, readonly=False, tracking=True, index=True)
    severity = fields.Selection(SEVERITIES, string='Severity', default='medium', required=True, tracking=True)
    user_id = fields.Many2one('res.users', string='Assignee', tracking=True, index=True)
    state = fields.Selection([
        ('new', 'New'), ('in_progress', 'In Progress'), ('resolved', 'Resolved'), ('closed', 'Closed'),
    ], string='Status', default='new', required=True, tracking=True, index=True)
    date_opened = fields.Datetime(string='Opened On', default=fields.Datetime.now, readonly=True)
    sla_deadline = fields.Datetime(string='SLA Deadline', compute='_compute_sla_deadline', store=True)
    date_resolved = fields.Datetime(string='Resolved On', readonly=True, copy=False)
    closed_without_resolution = fields.Boolean(
        string='Closed Without Resolution', readonly=True, copy=False,
        help='Set when the complaint was closed while its resolution was empty. '
             'Such complaints are never counted as resolved in time.')
    sla_state = fields.Selection([
        ('ok', 'On Track'), ('at_risk', 'At Risk'), ('breached', 'Breached'),
        ('met', 'Resolved in Time'), ('late', 'Resolved Late'),
        ('unresolved', 'Closed Without Resolution'),
    ], string='SLA', compute='_compute_sla_state')
    resolution = fields.Text(string='Resolution', tracking=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    color = fields.Integer()

    @api.depends('order_id.branch_id')
    def _compute_branch_id(self):
        for rec in self:
            if rec.order_id.branch_id:
                rec.branch_id = rec.order_id.branch_id

    def _sla_hours(self, severity):
        """Hours of the SLA parameter; the default applies only when the parameter is missing."""
        default = float(DEFAULT_SLA_HOURS[severity])
        value = self.env['ir.config_parameter'].sudo().get_float('call_center.sla_hours_%s' % severity, default)
        if value <= 0:
            raise ValidationError(_('The SLA hours of severity "%(severity)s" must be positive (found %(value)s).',
                                    severity=severity, value=value))
        return value

    @api.depends('severity', 'date_opened')
    def _compute_sla_deadline(self):
        for rec in self:
            start = rec.date_opened or fields.Datetime.now()
            rec.sla_deadline = start + timedelta(hours=self._sla_hours(rec.severity))

    @api.depends('state', 'sla_deadline', 'date_resolved', 'date_opened', 'closed_without_resolution')
    def _compute_sla_state(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.state == 'closed' and rec.closed_without_resolution:
                rec.sla_state = 'unresolved'
            elif rec.state in ('resolved', 'closed'):
                rec.sla_state = 'late' if (rec.date_resolved and rec.sla_deadline
                                           and rec.date_resolved > rec.sla_deadline) else 'met'
            elif not rec.sla_deadline:
                rec.sla_state = 'ok'
            elif now > rec.sla_deadline:
                rec.sla_state = 'breached'
            else:
                total = (rec.sla_deadline - (rec.date_opened or now)).total_seconds() or 1
                left = (rec.sla_deadline - now).total_seconds()
                rec.sla_state = 'at_risk' if left / total < 0.25 else 'ok'

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('call.center.complaint') or '/'
            if vals.get('type_id') and not vals.get('severity'):
                complaint_type = self.env['call.center.complaint.type'].browse(vals['type_id'])
                vals['severity'] = complaint_type.default_severity or 'medium'
        return super().create(vals_list)

    @api.onchange('type_id')
    def _onchange_type_id(self):
        if self.type_id and (not self.severity or not self._origin.id):
            self.severity = self.type_id.default_severity or 'medium'

    @api.constrains('type_id', 'description')
    def _check_other_description(self):
        for rec in self:
            if rec.type_id.is_other and not (rec.description or '').strip():
                raise ValidationError(_('A description is required for the Other complaint type.'))

    def action_start(self):
        self.write({'state': 'in_progress', 'user_id': self.env.uid})
        return True

    def action_resolve(self):
        for rec in self:
            if not (rec.resolution or '').strip():
                raise UserError(_('Write the resolution before resolving the complaint.'))
        self.write({'state': 'resolved', 'date_resolved': fields.Datetime.now()})
        return True

    def action_close(self):
        # Closing never requires a resolution; an empty one is recorded, not counted as resolved.
        for rec in self:
            has_resolution = bool((rec.resolution or '').strip())
            vals = {'state': 'closed'}
            if not has_resolution:
                vals['closed_without_resolution'] = True
            elif not rec.date_resolved:
                vals['date_resolved'] = fields.Datetime.now()
            rec.write(vals)
        return True

    def action_reopen(self):
        self.write({'state': 'in_progress', 'date_resolved': False, 'closed_without_resolution': False})
        return True

    def action_recompute_sla_deadline(self):
        """Apply the current SLA parameters to the open complaints (managers only)."""
        if not self.env.su and not self._cc_user_in_group(self.env.user, GROUP_MANAGER):
            raise AccessError(_('Only Call Center managers can recompute SLA deadlines.'))
        open_complaints = self.sudo().search([('state', 'in', ('new', 'in_progress'))])
        for rec in open_complaints:
            rec.write({'sla_deadline': (rec.date_opened or fields.Datetime.now())
                       + timedelta(hours=self._sla_hours(rec.severity))})
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'sticky': False,
                       'message': _('SLA deadlines recomputed for %s open complaint(s).', len(open_complaints))},
        }

    @api.model
    def console_get_complaint_types(self, token):
        self._console_session(token)
        types = self.env['call.center.complaint.type'].sudo().search([('active', '=', True)])
        return [{'id': t.id, 'name': t.name, 'default_severity': t.default_severity or ''} for t in types]

    @api.model
    def console_create(self, token, vals):
        self._console_session(token)
        subject = (vals.get('subject') or '').strip()
        if not subject or not vals.get('partner_id') or not vals.get('type_id'):
            raise UserError(_('Customer, subject and complaint type are required.'))
        rec = self.create({
            'subject': subject,
            'description': vals.get('description') or False,
            'partner_id': int(vals['partner_id']),
            'order_id': int(vals['order_id']) if vals.get('order_id') else False,
            'severity': vals.get('severity') or 'medium',
            'type_id': int(vals.get('type_id') or 0),
        })
        return {'id': rec.id, 'name': rec.name}
