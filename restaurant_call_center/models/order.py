# -*- coding: utf-8 -*-
import logging
import re
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_amount

from .mixin import GROUP_MANAGER
from .utils import get_product_description

_logger = logging.getLogger(__name__)

ORDER_STATES = [
    ('draft', 'Draft'),
    ('taken', 'Taken'),
    ('preparing', 'Preparing'),
    ('ready', 'Ready'),
    ('out_for_delivery', 'Out for Delivery'),
    ('delivered', 'Delivered'),
    ('cancelled', 'Cancelled'),
]
ACTIVE_STATES = ('taken', 'preparing', 'ready', 'out_for_delivery')
TRANSITIONS = {
    'taken': ('preparing',),
    'preparing': ('ready',),
    'ready': ('out_for_delivery', 'delivered'),
    'out_for_delivery': ('delivered',),
}
NOTIFY_KEYS = {'state', 'courier_name', 'courier_phone', 'branch_id', 'push_state', 'expected_payment_method_id', 'queue_reason',
               'scheduled_datetime', 'internal_note', 'customer_note'}


class CallCenterOrder(models.Model):
    _name = 'call.center.order'
    _description = 'Call Center Order'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'call.center.bus.mixin']
    _order = 'id desc'

    name = fields.Char(string='Reference', default='/', copy=False, readonly=True, index=True)
    state = fields.Selection(ORDER_STATES, string='Status', default='draft', required=True,
                             tracking=True, copy=False, index=True)
    order_type = fields.Selection([('delivery', 'Delivery'), ('pickup', 'Pickup')],
                                  string='Order Type', default='delivery', required=True, tracking=True)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    date_order = fields.Datetime(string='Order Date', default=fields.Datetime.now, copy=False, index=True)
    agent_id = fields.Many2one('res.users', string='Agent Login', default=lambda self: self.env.user,
                               tracking=True, index=True,
                               help='Technical audit field: the (shared) Odoo login.')
    cc_agent_id = fields.Many2one('call.center.agent', string='Employee', index=True, readonly=True, copy=False,
                                  help='The employee who took the order, taken from the console session.')
    agent_session_id = fields.Many2one('call.center.agent.session', string='Working Session', index=True,
                                       readonly=True, copy=False, ondelete='set null')
    call_id = fields.Many2one('call.center.call', string='Call', copy=False, ondelete='set null')

    # Customer & delivery
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, tracking=True, index=True)
    phone = fields.Char(string='Phone')
    delivery_partner_id = fields.Many2one('res.partner', string='Delivery Address',
                                          domain="['|', ('id', '=', partner_id), ('parent_id', '=', partner_id)]")
    delivery_address = fields.Text(string='Address', compute='_compute_delivery_address',
                                   store=True, readonly=False)
    latitude = fields.Float(string='Latitude', digits=(10, 7), copy=False)
    longitude = fields.Float(string='Longitude', digits=(10, 7), copy=False)

    # Routing
    suggested_branch_id = fields.Many2one('call.center.branch', string='Suggested Branch', copy=False)
    branch_id = fields.Many2one('call.center.branch', string='Receiving Branch', tracking=True, index=True)
    branch_override = fields.Boolean(string='Branch Overridden', compute='_compute_branch_override', store=True)
    override_reason = fields.Char(string='Override Reason', tracking=True)
    route_note = fields.Char(string='Routing Result', copy=False)

    # Lines
    line_ids = fields.One2many('call.center.order.line', 'order_id', string='Items', copy=True)
    delivery_fee = fields.Monetary(string='Delivery Fee', copy=False, currency_field='currency_id', default=0.0)
    delivery_fee_line_id = fields.Many2one('call.center.order.line', string='Delivery Fee Line',
                                           copy=False, ondelete='set null')
    amount_untaxed = fields.Monetary(string='Untaxed Amount', compute='_compute_amount_total', store=True,
                                     currency_field='currency_id')
    amount_tax = fields.Monetary(string='Taxes', compute='_compute_amount_total', store=True,
                                 currency_field='currency_id')
    amount_total = fields.Monetary(string='Total (incl. tax)', compute='_compute_amount_total', store=True,
                                   currency_field='currency_id',
                                   help='Tax included, computed like the target register does: product taxes of the '
                                        'register company mapped through its fiscal position.')

    # Dual notes
    internal_note = fields.Text(string='Internal Note (Branch)', tracking=True,
                                help='Visible to the receiving branch only.')
    customer_note = fields.Text(string='Customer Note', tracking=True,
                                help='Requests made by the customer; printed/visible on the branch side.')

    # Payment
    expected_payment_method_id = fields.Many2one(
        'pos.payment.method', string='Expected Payment Method', tracking=True,
        domain="[('id', 'in', available_payment_method_ids)]",
        help='Informational: how the customer says he will pay. No payment is created; '
             'the payment is taken at the register.')
    available_payment_method_ids = fields.Many2many(
        'pos.payment.method', 'call_center_order_payment_method_rel', 'order_id', 'method_id',
        compute='_compute_available_payment_method_ids', store=True, compute_sudo=True,
        string='Available Payment Methods')

    # Scheduling
    is_scheduled = fields.Boolean(string='Scheduled Order', tracking=True, copy=False)
    scheduled_datetime = fields.Datetime(string='Scheduled For', tracking=True, copy=False)
    order_timing = fields.Selection([
        ('immediate', 'Immediate'),
        ('scheduled_future', 'Scheduled'),
        ('scheduled_today', 'Scheduled Today'),
        ('scheduled_due', 'Scheduled - Due'),
    ], string='Timing', compute='_compute_order_timing')

    # POS push
    push_state = fields.Selection([
        ('not_pushed', 'Not Sent'),
        ('queued', 'Queued'),
        ('pushed', 'Sent to POS'),
        ('failed', 'Failed'),
    ], string='POS Status', default='not_pushed', copy=False, tracking=True, index=True)
    push_error = fields.Text(string='POS Error', copy=False)
    queue_reason = fields.Selection([
        ('no_session', 'Waiting for an open POS session'),
        ('scheduled', 'Waiting for the scheduled time'),
        ('manual', 'Manual retry'),
    ], string='Queue Reason', copy=False)
    pos_config_id = fields.Many2one('pos.config', string='POS Register', copy=False, ondelete='set null')
    pos_session_id = fields.Many2one('pos.session', string='POS Session', copy=False, ondelete='set null')
    pos_order_id = fields.Many2one('pos.order', string='POS Order', copy=False, ondelete='set null')

    # Courier
    courier_name = fields.Char(string='Courier', tracking=True)
    courier_phone = fields.Char(string='Courier Phone', tracking=True)

    # Cancellation
    cancel_reason_id = fields.Many2one('call.center.cancel.reason', string='Cancellation Reason',
                                       copy=False, tracking=True)
    cancel_note = fields.Text(string='Cancellation Notes', copy=False)
    cancelled_by_id = fields.Many2one('res.users', string='Cancelled By', copy=False)
    cancelled_date = fields.Datetime(string='Cancelled On', copy=False)
    cancelled_from = fields.Selection([
        ('call_center', 'Call Center'),
        ('branch', 'Receiving Branch'),
        ('pos', 'POS'),
    ], string='Cancelled From', copy=False)

    complaint_ids = fields.One2many('call.center.complaint', 'order_id', string='Complaints')
    complaint_count = fields.Integer(compute='_compute_complaint_count')

    # ------------------------------------------------------------------
    # Computes & constraints
    # ------------------------------------------------------------------
    @api.depends('line_ids.subtotal', 'line_ids.tax_amount', 'line_ids.total')
    def _compute_amount_total(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: not l.combo_parent_id)
            rec.amount_untaxed = sum(lines.mapped('subtotal'))
            rec.amount_tax = sum(lines.mapped('tax_amount'))
            rec.amount_total = sum(lines.mapped('total'))

    def _tax_config(self):
        """The register that will receive the order (taxes and fiscal position come from it)."""
        self.ensure_one()
        configs = self.branch_id._get_target_pos_configs(self.order_type) if self.branch_id else self.env['pos.config']
        return configs[:1].sudo()

    @api.model
    def _cc_tax_amounts(self, config, fallback_company, partner, product, price_unit, qty):
        """Single source of truth for tax maths: same rules as the register.

        Returns the amounts before tax, tax and including tax of a line, and the taxes used.
        """
        product = product.sudo()
        company = (config.company_id if config else False) or fallback_company
        currency = (config.currency_id if config else False) or company.currency_id
        taxes = product.taxes_id.filtered(lambda t: t.company_id == company)
        fpos = config.default_fiscal_position_id if config else self.env['account.fiscal.position']
        if fpos:
            taxes = fpos.sudo().map_tax(taxes)
        res = taxes.compute_all(price_unit, currency, qty, product=product, partner=partner)
        return {
            'untaxed': res['total_excluded'],
            'total': res['total_included'],
            'tax': res['total_included'] - res['total_excluded'],
            'taxes': taxes,
            'currency': currency,
        }

    @api.depends('delivery_partner_id')
    def _compute_delivery_address(self):
        for rec in self:
            if rec.delivery_partner_id:
                rec.delivery_address = rec.delivery_partner_id._display_address(without_name=True)
            elif not rec.delivery_address:
                rec.delivery_address = False

    @api.depends('branch_id', 'suggested_branch_id')
    def _compute_branch_override(self):
        for rec in self:
            rec.branch_override = bool(rec.suggested_branch_id and rec.branch_id
                                       and rec.suggested_branch_id != rec.branch_id)

    def _get_available_payment_methods(self):
        """Methods accepted by the registers of the branch for this order type (sudo)."""
        self.ensure_one()
        Method = self.env['pos.payment.method'].sudo()
        methods = Method
        if self.branch_id:
            methods = self.branch_id._get_target_pos_configs(self.order_type).mapped('payment_method_ids')
        if not methods:
            methods = Method.search([('company_id', '=', self.company_id.id)])
        return methods

    @api.depends('branch_id', 'company_id', 'order_type',
                 'branch_id.pos_config_ids.payment_method_ids',
                 'branch_id.pos_config_ids.is_call_center_register',
                 'branch_id.pos_config_ids.call_center_channel')
    def _compute_available_payment_method_ids(self):
        for rec in self:
            rec.available_payment_method_ids = rec._get_available_payment_methods()

    @api.constrains('expected_payment_method_id', 'branch_id', 'order_type')
    def _check_expected_payment_method(self):
        for rec in self:
            method = rec.expected_payment_method_id
            if method and method not in rec._get_available_payment_methods():
                raise ValidationError(_('The payment method "%(method)s" is not accepted by the registers of '
                                        '%(branch)s for %(type)s orders.', method=method.sudo().name,
                                        branch=rec.branch_id.name or _('this branch'),
                                        type=dict(rec._fields['order_type'].selection).get(rec.order_type)))

    @api.depends('is_scheduled', 'scheduled_datetime')
    def _compute_order_timing(self):
        now = fields.Datetime.now()
        for rec in self:
            if not rec.is_scheduled or not rec.scheduled_datetime:
                rec.order_timing = 'immediate'
            elif rec.scheduled_datetime <= now:
                rec.order_timing = 'scheduled_due'
            elif rec.scheduled_datetime.date() == now.date():
                rec.order_timing = 'scheduled_today'
            else:
                rec.order_timing = 'scheduled_future'

    def _compute_complaint_count(self):
        for rec in self:
            rec.complaint_count = len(rec.complaint_ids)

    @api.constrains('branch_override', 'override_reason', 'branch_id', 'suggested_branch_id')
    def _check_override_reason(self):
        for rec in self:
            if rec.branch_override and not (rec.override_reason or '').strip():
                raise ValidationError(_('A reason is mandatory when the routed branch is overridden.'))

    @api.constrains('is_scheduled', 'scheduled_datetime')
    def _check_schedule(self):
        for rec in self:
            if rec.is_scheduled and not rec.scheduled_datetime:
                raise ValidationError(_('Please choose the date and time of the scheduled order.'))

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        if self.partner_id:
            self.phone = self.partner_id.phone or self.phone
            if self.order_type == 'delivery':
                addresses = self.partner_id.child_ids.filtered(lambda c: c.type == 'delivery')
                self.delivery_partner_id = addresses[:1] or self.partner_id

    @api.onchange('delivery_partner_id', 'order_type')
    def _onchange_route(self):
        if self.order_type == 'delivery' and self.delivery_partner_id and self.state == 'draft':
            self._apply_routing()

    @api.onchange('is_scheduled')
    def _onchange_is_scheduled(self):
        if not self.is_scheduled:
            self.scheduled_datetime = False

    @api.onchange('branch_id')
    def _onchange_branch_id(self):
        if self.expected_payment_method_id and \
                self.expected_payment_method_id not in self._get_available_payment_methods():
            self.expected_payment_method_id = False

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') in ('/', False):
                vals['name'] = self.env['ir.sequence'].next_by_code('call.center.order') or '/'
            if vals.get('branch_id') and not vals.get('suggested_branch_id'):
                vals['suggested_branch_id'] = vals['branch_id']
            if vals.get('partner_id') and not vals.get('phone'):
                vals['phone'] = self.env['res.partner'].browse(vals['partner_id']).phone or False
        orders = super().create(vals_list)
        return orders

    def write(self, vals):
        if not self.env.su and not self.env.context.get('cc_internal'):
            if 'state' in vals:
                raise AccessError(_('The order status can only be changed with the status buttons.'))
            if {'cancel_reason_id', 'cancel_note', 'cancelled_by_id', 'cancelled_date', 'cancelled_from'} & set(vals):
                raise AccessError(_('Use the cancellation wizard to cancel an order.'))
            if {'courier_name', 'courier_phone'} & set(vals):
                for rec in self:
                    if not rec._is_branch_staff():
                        raise AccessError(_('Only the receiving branch can assign or update the courier.'))
        res = super().write(vals)
        if 'delivery_fee' in vals:
            for rec in self:
                rec._sync_delivery_fee_line()
                rec._sync_to_pos_order()
        if 'internal_note' in vals or 'customer_note' in vals:
            self._sync_to_pos_order()
        if NOTIFY_KEYS & set(vals):
            self._notify_update()
        return res

    def unlink(self):
        for rec in self:
            if rec.state not in ('draft', 'cancelled'):
                raise UserError(_('Only draft or cancelled orders can be deleted. Cancel the order instead.'))
        return super().unlink()

    # ------------------------------------------------------------------
    # Permissions
    # ------------------------------------------------------------------
    def _is_cc_manager(self, user=None):
        return self._cc_user_in_group(user or self.env.user, GROUP_MANAGER)

    def _is_branch_staff(self, user=None):
        self.ensure_one()
        user = user or self.env.user
        if self.env.su or self._is_cc_manager(user):
            return True
        branch = self.branch_id.sudo()
        return user in (branch.user_ids | branch.manager_user_ids)

    def _check_branch_staff(self):
        for rec in self:
            if not rec._is_branch_staff():
                raise AccessError(_('Only staff of the receiving branch can update the order status.'))

    def _cancel_side(self):
        """Return 'call_center' / 'branch' if the user may cancel, else False."""
        self.ensure_one()
        if self.env.su:
            return 'call_center'
        user = self.env.user
        if self._is_cc_manager(user):
            return 'call_center'
        if self._cc_user_in_group(user, 'restaurant_call_center.group_call_center_branch_manager') \
                and user in self.branch_id.sudo().manager_user_ids:
            return 'branch'
        return False

    # ------------------------------------------------------------------
    # Routing & branch override
    # ------------------------------------------------------------------
    def _delivery_fee_product(self):
        self.ensure_one()
        product = self.branch_id.delivery_product_id if self.branch_id else False
        if not product:
            product_id = int(self.env['ir.config_parameter'].sudo().get_param(
                'call_center.delivery_product_id', '0') or 0)
            product = self.env['product.product'].sudo().browse(product_id).exists()
        if not product:
            raise UserError(_('No delivery fee product is configured. Set call_center.delivery_product_id '
                              'or the branch delivery fee product.'))
        return product

    def _sync_delivery_fee_line(self):
        for rec in self:
            fee_lines = rec.line_ids.filtered(lambda l: l.is_delivery_fee)
            if rec.order_type != 'delivery' or not rec.delivery_fee:
                if rec.delivery_fee_line_id:
                    rec.delivery_fee_line_id.with_context(cc_internal=True).unlink()
                if fee_lines:
                    fee_lines.with_context(cc_internal=True).unlink()
                rec.delivery_fee_line_id = False
                rec.delivery_fee = 0.0 if rec.order_type != 'delivery' else rec.delivery_fee
                continue
            product = rec._delivery_fee_product()
            line = rec.delivery_fee_line_id or fee_lines[:1]
            vals = {'product_id': product.id, 'qty': 1.0, 'price_unit': rec.delivery_fee,
                    'is_delivery_fee': True, 'note': _('Delivery')}
            if line:
                line.with_context(cc_internal=True).write(vals)
            else:
                line = rec.env['call.center.order.line'].with_context(cc_internal=True).create(
                    dict(vals, order_id=rec.id))
            rec.delivery_fee_line_id = line
    def _apply_routing(self):
        for rec in self:
            partner = rec.delivery_partner_id or rec.partner_id
            if not partner:
                continue
            partner._cc_geolocate()
            lat, lng = partner.partner_latitude, partner.partner_longitude
            address = partner._display_address(without_name=True)
            branch, reason, dist = self.env['call.center.branch'].route_for_coordinates(lat, lng, address)
            rec.latitude, rec.longitude = lat, lng
            if branch:
                rec.suggested_branch_id = branch
                rec.branch_id = branch
                rec.override_reason = False
                rec.route_note = reason if dist is None else _('%(reason)s - %(dist).1f km', reason=reason, dist=dist)
                if rec.order_type == 'delivery':
                    rec.delivery_fee = branch._delivery_fee_for(lat, lng, address)
                    rec._sync_delivery_fee_line()

    def _combo_prices(self, product, qty, selection):
        """Return (combo item, quantity, unit price) for a combo selection."""
        qty = float(qty or 1.0)
        if product.type != 'combo':
            return []
        choices = product.combo_ids.sorted('sequence')
        if not choices:
            return []
        currency = self.currency_id or self.env.company.currency_id
        branch = self.branch_id or self.env['call.center.branch'].browse(
            int(self.env.context.get('branch_id') or 0))
        combo_price = branch.get_product_price(product) if branch else product.lst_price
        base_prices = [float(choice.base_price or 0.0) for choice in choices]
        total_base = sum(base_prices)
        shares = []
        if total_base:
            for index, base in enumerate(base_prices):
                if index == len(choices) - 1:
                    share = combo_price - sum(shares)
                else:
                    share = currency.round(combo_price * base / total_base)
                shares.append(share)
        else:
            for index in range(len(choices)):
                share = (combo_price - sum(shares)) if index == len(choices) - 1 else currency.round(combo_price / len(choices))
                shares.append(share)

        selection_by_choice = {}
        for choice_selection in selection or []:
            selection_by_choice[int(choice_selection.get('combo_id') or 0)] = choice_selection

        result = []
        for choice, share in zip(choices, shares):
            choice_selection = selection_by_choice.get(choice.id)
            if not choice_selection:
                raise UserError(_('Choice "%(choice)s" requires at least one item.', choice=choice.name))
            qty_max = getattr(choice, 'qty_max', 1) or 1
            qty_free = getattr(choice, 'qty_free', 1) or 0
            chosen = []
            total_chosen = 0.0
            for item_vals in choice_selection.get('items') or []:
                item = self.env['product.combo.item'].sudo().browse(int(item_vals.get('combo_item_id') or 0)).exists()
                item_qty = float(item_vals.get('qty') or 0.0)
                if item and item_qty:
                    if item.combo_id.id != choice.id:
                        raise UserError(_('Choice "%(choice)s" contains an item from another choice.', choice=choice.name))
                    availability = branch._availability(item.product_id) if branch else {}
                    if availability.get(item.product_id.id):
                        raise UserError(_('The selected item is not available for choice "%(choice)s".', choice=choice.name))
                    chosen.append((item, item_qty))
                    total_chosen += item_qty
            if total_chosen <= 0:
                raise UserError(_('Choice "%(choice)s" requires at least one item.', choice=choice.name))
            if total_chosen * qty > qty_max * qty:
                raise UserError(_('Choice "%(choice)s" exceeds the limit of %(limit)s item(s).',
                                 choice=choice.name, limit=qty_max))

            free_units = qty_free * qty
            free_pool = share * qty
            for item, item_qty in chosen:
                scaled_qty = item_qty * qty
                free_qty = min(free_units, scaled_qty)
                if free_qty:
                    free_price = (free_pool / free_units) if free_units else 0.0
                    result.append((item, free_qty, currency.round(free_price)))
                    free_units -= free_qty
                    free_pool -= currency.round(free_price * free_qty)
                extra_qty = scaled_qty - free_qty
                if extra_qty:
                    result.append((item, extra_qty, currency.round(item.extra_price)))
        return result

    def action_open_pos_order(self):
        self.ensure_one()
        if not self.pos_order_id:
            raise UserError(_('No POS order is linked to this order.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('POS Order'),
            'res_model': 'pos.order',
            'res_id': self.pos_order_id.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_take_payment(self):
        self.ensure_one()
        if not self.pos_order_id:
            raise UserError(_('No POS order is linked to this order.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Take payment'),
            'res_model': 'call.center.payment.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_order_id': self.id,
                        'default_pos_order_id': self.pos_order_id.id,
                        'default_amount': self.pos_order_id.amount_total - self.pos_order_id.amount_paid},
        }

    def action_route(self):
        for rec in self:
            rec._apply_routing()
        return True

    def action_override_branch(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Override Branch'),
            'res_model': 'call.center.branch.override.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_order_id': self.id},
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _check_lines_availability(self):
        """An empty branch menu means every product is available (documented, not rejected)."""
        for rec in self:
            blocked = rec.branch_id._availability(rec.line_ids.mapped('product_id'), check_stock=False)
            for line in rec.line_ids:
                if blocked.get(line.product_id.id):
                    raise UserError(_('"%(product)s" is not available in %(branch)s.',
                                      product=line.product_id.display_name, branch=rec.branch_id.name))

    def action_confirm(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.state != 'draft':
                continue
            if not rec.line_ids:
                raise UserError(_('Add at least one item to the order.'))
            if not rec.branch_id:
                raise UserError(_('Choose the receiving branch.'))
            if rec.order_type == 'delivery' and not (rec.delivery_partner_id or rec.delivery_address):
                raise UserError(_('A delivery address is required for delivery orders.'))
            if rec.is_scheduled and (not rec.scheduled_datetime or rec.scheduled_datetime < now - timedelta(minutes=1)):
                raise UserError(_('The scheduled time must be in the future.'))
            rec._check_lines_availability()
            rec.with_context(cc_internal=True).write({'state': 'taken'})
            rec.message_post(body=_('Order taken by %(agent)s and sent to %(branch)s. Total (incl. tax): %(total)s',
                                    agent=rec.cc_agent_id.name or rec.agent_id.name or self.env.user.name,
                                    branch=rec.branch_id.name,
                                    total=format_amount(self.env, rec.amount_total, rec.currency_id)))
        self._push_to_pos()
        self._notify_update()
        return True

    def _set_state(self, new_state):
        for rec in self:
            if new_state not in TRANSITIONS.get(rec.state, ()):
                raise UserError(_('Invalid status change: %(old)s -> %(new)s.',
                                  old=dict(ORDER_STATES).get(rec.state), new=dict(ORDER_STATES).get(new_state)))
            rec._check_branch_staff()
            rec.with_context(cc_internal=True).write({'state': new_state})
        self._notify_update()
        return True

    def action_start_preparing(self):
        return self._set_state('preparing')

    def action_mark_ready(self):
        return self._set_state('ready')

    def action_out_for_delivery(self):
        if any(rec.order_type != 'delivery' for rec in self):
            raise UserError(_('Pickup orders cannot be sent out for delivery.'))
        return self._set_state('out_for_delivery')

    def action_delivered(self):
        return self._set_state('delivered')

    def action_retry_push(self):
        self.filtered(lambda o: o.push_state == 'failed').with_context(cc_internal=True).write(
            {'push_state': 'queued', 'queue_reason': 'manual'})
        self._push_to_pos()
        return True

    # ------------------------------------------------------------------
    # Cancellation (two-way)
    # ------------------------------------------------------------------
    def action_cancel(self):
        self.ensure_one()
        if self.state in ('delivered', 'cancelled'):
            raise UserError(_('This order can no longer be cancelled.'))
        if not self._cancel_side():
            raise AccessError(_('Only a Call Center Manager or the Branch Manager of %s can cancel this order.',
                                self.branch_id.name or _('the branch')))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cancel Order'),
            'res_model': 'call.center.cancel.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def _do_cancel(self, reason, note, origin=None):
        for rec in self:
            side = origin or rec._cancel_side()
            if not side:
                raise AccessError(_('Only a Call Center Manager or the Branch Manager of %s can cancel this order.',
                                    rec.branch_id.name or _('the branch')))
            if rec.state in ('delivered', 'cancelled'):
                raise UserError(_('Order %s can no longer be cancelled.', rec.name))
            pos_order = rec.pos_order_id.sudo()
            if pos_order:
                if pos_order.state not in ('draft', 'cancel'):
                    raise UserError(_('POS order %(pos)s is already %(state)s. Refund it from the POS instead.',
                                      pos=pos_order.display_name, state=pos_order.state))
                if pos_order.state == 'draft':
                    pos_order.with_context(cc_skip_sync=True).write({'state': 'cancel'})
            rec.with_context(cc_internal=True).write({
                'state': 'cancelled',
                'cancel_reason_id': reason.id,
                'cancel_note': note,
                'cancelled_by_id': self.env.user.id,
                'cancelled_date': fields.Datetime.now(),
                'cancelled_from': side,
            })
            rec.message_post(body=Markup('<p><strong>%s</strong> (%s)</p><ul><li>%s: %s</li><li>%s: %s</li></ul>') % (
                _('Order cancelled'), dict(rec._fields['cancelled_from'].selection).get(side),
                _('Reason'), reason.display_name, _('Notes'), note or '-'))
        self._notify_update()
        return True

    @api.model
    def _sync_cancel_from_pos(self, pos_orders):
        orders = self.sudo().search([('pos_order_id', 'in', pos_orders.ids),
                                     ('state', 'not in', ('cancelled', 'delivered'))])
        reason = self.env.ref('restaurant_call_center.cancel_reason_pos', raise_if_not_found=False)
        for rec in orders:
            rec.with_context(cc_internal=True).write({
                'state': 'cancelled',
                'cancel_reason_id': reason.id if reason else False,
                'cancel_note': _('Cancelled from the POS by %s.', self.env.user.name),
                'cancelled_by_id': self.env.user.id,
                'cancelled_date': fields.Datetime.now(),
                'cancelled_from': 'pos',
            })
            rec.message_post(body=_('Order cancelled from the POS by %s.', self.env.user.name))
        orders._notify_update()

    # ------------------------------------------------------------------
    # POS / KDS push
    # ------------------------------------------------------------------
    def _is_schedule_due(self):
        self.ensure_one()
        if not self.is_scheduled or not self.scheduled_datetime:
            return True
        lead = self.env['ir.config_parameter'].sudo().get_int('call_center.schedule_lead_minutes', 60)
        return self.scheduled_datetime - timedelta(minutes=lead) <= fields.Datetime.now()

    def _find_target_session(self):
        self.ensure_one()
        configs = self.branch_id._get_target_pos_configs(self.order_type)
        if not configs:
            return self.env['pos.session']
        return self.env['pos.session'].sudo().search(
            [('config_id', 'in', configs.ids), ('state', '=', 'opened')], order='id desc', limit=1)

    def _mark_queued(self, reason, message):
        self.ensure_one()
        if self.push_state != 'queued' or self.queue_reason != reason:
            self.with_context(cc_internal=True).write(
                {'push_state': 'queued', 'queue_reason': reason, 'push_error': False})
            self.message_post(body=message)

    def _push_to_pos(self):
        """Send taken orders to the open POS session of the branch or queue them."""
        for rec in self:
            if rec.state in ('draft', 'cancelled', 'delivered') or rec.pos_order_id or rec.push_state == 'pushed':
                continue
            if not rec.branch_id:
                continue
            if rec.is_scheduled and not rec._is_schedule_due():
                rec._mark_queued('scheduled', _('Scheduled order queued until %s.',
                                                fields.Datetime.to_string(rec.scheduled_datetime)))
                continue
            session = rec._find_target_session()
            if not session:
                rec._mark_queued('no_session', _('No open POS session for %s: the order is queued and will be sent '
                                                 'automatically when a session opens.', rec.branch_id.name))
                continue
            rec._create_pos_order(session)

    def _pos_vals_lines(self, session):
        self.ensure_one()
        config = session.config_id
        lines, amount_tax, amount_total = [], 0.0, 0.0
        for line in self.line_ids:
            if line.combo_parent_id:
                continue
            product = line.product_id
            if line.combo_line_ids:
                child_amounts = [self._cc_tax_amounts(config, session.company_id, self.partner_id,
                                                      child.product_id, child.price_unit, child.qty)
                                 for child in line.combo_line_ids]
                amount_tax += sum(a['tax'] for a in child_amounts)
                amount_total += sum(a['total'] for a in child_amounts)
                line_vals = {
                    'product_id': product.id,
                    'qty': line.qty,
                    'price_unit': 0.0,
                    'discount': 0.0,
                    'price_subtotal': sum(a['untaxed'] for a in child_amounts),
                    'price_subtotal_incl': sum(a['total'] for a in child_amounts),
                    'tax_ids': [(6, 0, list(set(t.id for a in child_amounts for t in a['taxes'])))],
                    'full_product_name': product.display_name,
                }
                lines.append((0, 0, line_vals))
                continue
            amounts = self._cc_tax_amounts(config, session.company_id, self.partner_id, product,
                                           line.price_unit, line.qty)
            amount_tax += amounts['tax']
            amount_total += amounts['total']
            line_vals = {
                'product_id': product.id,
                'qty': line.qty,
                'price_unit': line.price_unit,
                'discount': 0.0,
                'price_subtotal': amounts['untaxed'],
                'price_subtotal_incl': amounts['total'],
                'tax_ids': [(6, 0, amounts['taxes'].ids)],
                'full_product_name': product.display_name,
            }
            if 'customer_note' in self.env['pos.order.line']._fields and line.note:
                line_vals['customer_note'] = line.note
            lines.append((0, 0, line_vals))
        currency = session.currency_id
        return lines, currency.round(amount_tax), currency.round(amount_total)

    def _kitchen_label(self):
        """Plain-text label shown by the POS/kitchen: reference, type and, if scheduled, the due time."""
        self.ensure_one()
        label = _('CC %(name)s - %(type)s', name=self.name,
                  type=dict(self._fields['order_type'].selection).get(self.order_type))
        if self.is_scheduled and self.scheduled_datetime:
            local = fields.Datetime.context_timestamp(
                self.with_context(tz=self.branch_id.tz or self.env.user.tz or 'UTC'), self.scheduled_datetime)
            label = _('%(label)s - DUE %(time)s', label=label, time=local.strftime('%d/%m %H:%M'))
        return label

    def _prepare_pos_order_vals(self, session):
        self.ensure_one()
        lines, amount_tax, amount_total = self._pos_vals_lines(session)
        PosOrder = self.env['pos.order']
        vals = {
            'session_id': session.id,
            'company_id': session.company_id.id,
            'partner_id': self.partner_id.id,
            'date_order': fields.Datetime.now(),
            'amount_tax': amount_tax,
            'amount_total': amount_total,
            'amount_paid': 0.0,
            'amount_return': 0.0,
            'lines': lines,
            'call_center_order_id': self.id,
        }
        if 'floating_order_name' in PosOrder._fields:
            vals['floating_order_name'] = self._kitchen_label()
        # Only the plain-text customer note is written. ``internal_note`` is parsed as JSON by the POS
        # front end and is deliberately never written by this module; the branch reads both notes in the
        # "Call Center" section of the POS order form.
        if 'general_customer_note' in PosOrder._fields:
            vals['general_customer_note'] = self.customer_note or False
        return vals

    def _create_pos_order(self, session):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                pos_order = self.env['pos.order'].sudo().create(self._prepare_pos_order_vals(session))
                for cc_parent in self.line_ids.filtered(lambda l: l.combo_line_ids):
                    pos_parent = pos_order.lines.filtered(
                        lambda l: l.product_id == cc_parent.product_id)[:1]
                    for cc_child in cc_parent.combo_line_ids:
                        amounts = self._cc_tax_amounts(session.config_id, session.company_id,
                                                       self.partner_id, cc_child.product_id,
                                                       cc_child.price_unit, cc_child.qty)
                        pos_order.lines.create({
                            'order_id': pos_order.id,
                            'product_id': cc_child.product_id.id,
                            'qty': cc_child.qty,
                            'price_unit': cc_child.price_unit,
                            'price_subtotal': amounts['untaxed'],
                            'price_subtotal_incl': amounts['total'],
                            'tax_ids': [(6, 0, amounts['taxes'].ids)],
                            **({'combo_parent_id': pos_parent.id} if 'combo_parent_id'
                               in self.env['pos.order.line']._fields and pos_parent else {}),
                            **({'combo_item_id': cc_child.combo_item_id.id} if 'combo_item_id'
                               in self.env['pos.order.line']._fields and cc_child.combo_item_id else {}),
                        })
                self.with_context(cc_internal=True).write({
                    'pos_order_id': pos_order.id,
                    'pos_session_id': session.id,
                    'pos_config_id': session.config_id.id,
                    'push_state': 'pushed',
                    'push_error': False,
                    'queue_reason': False,
                })
        except Exception as exc:  # noqa: BLE001 - recorded on the order and in the log, never silent
            _logger.exception('Call center order %s could not be pushed to the POS', self.name)
            self.with_context(cc_internal=True).write({'push_state': 'failed', 'push_error': str(exc)})
            self.message_post(body=_('Pushing the order to the POS failed: %s', exc))
            return False
        # Kitchen display + live refresh of the register (best effort)
        try:
            with self.env.cr.savepoint():
                self.env['pos.prep.order'].sudo().update_last_order_change(pos_order.sudo())
        except Exception as exc:  # noqa: BLE001 - reported on the order
            _logger.warning('Kitchen display update failed for %s: %s', self.name, exc, exc_info=True)
            self.message_post(body=_('The order was created in the POS but the kitchen display could not be updated: %s', exc))
        try:
            with self.env.cr.savepoint():
                session.config_id.sudo()._notify_synchronisation(
                    session.id, False, {'pos.order': pos_order.ids, 'pos.order.line': pos_order.lines.ids})
        except Exception as exc:  # noqa: BLE001 - reported on the order
            _logger.warning('POS synchronisation notification failed for %s: %s', self.name, exc, exc_info=True)
            self.message_post(body=_('The order was created in the POS but the register could not be refreshed '
                                     'automatically: %s', exc))
        self.message_post(body=_('Order sent to POS "%(config)s" (session %(session)s).',
                                 config=session.config_id.display_name, session=session.display_name))
        return True

    def _sync_to_pos_order(self):
        for rec in self.filtered('pos_order_id'):
            pos_order = rec.pos_order_id.sudo()
            if pos_order.state != 'draft':
                continue
            vals = {}
            if 'general_customer_note' in pos_order._fields:
                vals['general_customer_note'] = rec.customer_note or False
            if vals:
                pos_order.write(vals)
            # Keep combo parent and child lines in sync on draft POS orders.
            for cc_parent in rec.line_ids.filtered(lambda l: l.combo_line_ids):
                pos_parent = pos_order.lines.filtered(
                    lambda l: l.product_id == cc_parent.product_id)[:1]
                if pos_parent:
                    pos_parent.write({'qty': cc_parent.qty, 'price_unit': 0.0})
                    if 'combo_parent_id' in pos_order.lines._fields:
                        pos_order.lines.filtered(
                            lambda l: l.combo_parent_id == pos_parent).unlink()
                else:
                    pos_parent = pos_order.lines.create({
                        'order_id': pos_order.id,
                        'product_id': cc_parent.product_id.id,
                        'qty': cc_parent.qty,
                        'price_unit': 0.0,
                        'price_subtotal': 0.0,
                        'price_subtotal_incl': 0.0,
                    })
                for cc_child in cc_parent.combo_line_ids:
                    amounts = rec._cc_tax_amounts(pos_order.config_id, pos_order.company_id,
                                                  rec.partner_id, cc_child.product_id,
                                                  cc_child.price_unit, cc_child.qty)
                    pos_order.lines.create({
                        'order_id': pos_order.id,
                        'product_id': cc_child.product_id.id,
                        'qty': cc_child.qty,
                        'price_unit': cc_child.price_unit,
                        'price_subtotal': amounts['untaxed'],
                        'price_subtotal_incl': amounts['total'],
                        'tax_ids': [(6, 0, amounts['taxes'].ids)],
                        **({'combo_parent_id': pos_parent.id} if 'combo_parent_id'
                           in pos_order.lines._fields else {}),
                        **({'combo_item_id': cc_child.combo_item_id.id} if 'combo_item_id'
                           in pos_order.lines._fields and cc_child.combo_item_id else {}),
                    })
            # Keep the delivery fee line in a draft POS order in sync.
            fee_line = rec.delivery_fee_line_id
            if fee_line:
                pos_line = pos_order.lines.filtered(lambda l: l.product_id == fee_line.product_id)[:1]
                amounts = rec._cc_tax_amounts(pos_order.config_id, pos_order.company_id,
                                              rec.partner_id, fee_line.product_id,
                                              fee_line.price_unit, fee_line.qty)
                if pos_line:
                    pos_line.write({'price_unit': fee_line.price_unit,
                                    'price_subtotal': amounts['untaxed'],
                                    'price_subtotal_incl': amounts['total'],
                                    'tax_ids': [(6, 0, amounts['taxes'].ids)]})
                else:
                    pos_order.lines.create({
                        'order_id': pos_order.id,
                        'product_id': fee_line.product_id.id,
                        'qty': 1.0,
                        'price_unit': fee_line.price_unit,
                        'price_subtotal': amounts['untaxed'],
                        'price_subtotal_incl': amounts['total'],
                        'tax_ids': [(6, 0, amounts['taxes'].ids)],
                    })
            else:
                product = rec.branch_id.delivery_product_id if rec.branch_id else False
                if not product:
                    product_id = int(rec.env['ir.config_parameter'].sudo().get_param(
                        'call_center.delivery_product_id', '0') or 0)
                    product = rec.env['product.product'].browse(product_id)
                if product:
                    pos_order.lines.filtered(lambda l: l.product_id == product).unlink()

    @api.model
    def _cron_push_queued(self):
        """Push every queued order that has no POS order yet, whatever its status (scheduled ones when due)."""
        orders = self.sudo().search([('push_state', '=', 'queued'), ('pos_order_id', '=', False),
                                     ('state', 'not in', ('draft', 'cancelled', 'delivered'))])
        orders._push_to_pos()

    # ------------------------------------------------------------------
    # Bus notifications
    # ------------------------------------------------------------------
    def _notify_update(self):
        for rec in self:
            self._cc_bus_send('call_center_order_update', rec._console_summary())

    def _console_summary(self):
        self.ensure_one()
        labels = dict(ORDER_STATES)
        return {
            'id': self.id,
            'name': self.name,
            'state': self.state,
            'state_label': labels.get(self.state),
            'partner': self.partner_id.name or '',
            'branch': self.branch_id.name or '',
            'order_type': self.order_type,
            'total': self.amount_total,
            'courier_name': self.courier_name or '',
            'courier_phone': self.courier_phone or '',
            'push_state': self.push_state,
            'is_scheduled': self.is_scheduled,
            'scheduled': fields.Datetime.to_string(self.scheduled_datetime) if self.scheduled_datetime else '',
            'payment_method': self.expected_payment_method_id.name or '',
            'queue_reason': self.queue_reason or '',
            'push_error': self.push_error or '',
            'amount_tax': self.amount_tax,
            'delivery_fee': self.delivery_fee,
            'pos_amount_paid': self.pos_order_id.amount_paid if self.pos_order_id else 0.0,
            'pos_paid': bool(self.pos_order_id and self.pos_order_id.state == 'paid'),
            'internal_note': self.internal_note or '',
            'customer_note': self.customer_note or '',
            'cancel_reason': self.cancel_reason_id.name or '',
            'date': fields.Datetime.to_string(self.date_order) if self.date_order else '',
            'lines': ', '.join('%g x %s' % (l.qty, l.product_id.display_name) for l in self.line_ids),
        }

    # ------------------------------------------------------------------
    # Reorder / complaints
    # ------------------------------------------------------------------
    def _clone_as_draft(self):
        """Clone items, branch, address and notes into a fresh draft order."""
        self.ensure_one()
        skipped = []
        lines = []
        branch = self.branch_id
        for line in self.line_ids:
            branch_line = branch._branch_line(line.product_id) if branch else False
            if branch and branch.product_line_ids and (
                    not branch_line or not branch_line.is_available or branch_line.is_86):
                skipped.append(line.product_id.display_name)
                continue
            lines.append((0, 0, {'product_id': line.product_id.id, 'qty': line.qty, 'note': line.note}))
        new = self.create({
            'partner_id': self.partner_id.id,
            'phone': self.phone,
            'order_type': self.order_type,
            'delivery_partner_id': self.delivery_partner_id.id,
            'delivery_address': self.delivery_address,
            'latitude': self.latitude,
            'longitude': self.longitude,
            'branch_id': self.branch_id.id,
            'suggested_branch_id': self.branch_id.id,
            'internal_note': self.internal_note,
            'customer_note': self.customer_note,
            'expected_payment_method_id': self.expected_payment_method_id.id,
            'line_ids': lines,
            'agent_id': self.env.uid,
        })
        new.message_post(body=_('Created from order %s (repeat order).', self.name))
        return new, skipped

    def _clone_data(self, branch=None):
        """Data of this order for a new cart, without creating anything (the draft is created on submit)."""
        self.ensure_one()
        branch = branch or self.branch_id
        availability = branch._availability(self.line_ids.mapped('product_id')) if branch else {}
        skipped, lines = [], []
        for line in self.line_ids:
            if availability.get(line.product_id.id):
                skipped.append(line.product_id.display_name)
                continue
            lines.append({
                'product_id': line.product_id.id, 'name': line.product_id.display_name, 'qty': line.qty,
                'price': branch.get_product_price(line.product_id) if branch else line.price_unit,
                'note': line.note or '', 'description': line.description or '',
            })
        return {
            'source_order': self.name,
            'branch_id': self.branch_id.id,
            'order_type': self.order_type,
            'delivery_partner_id': self.delivery_partner_id.id,
            'internal_note': self.internal_note or '',
            'customer_note': self.customer_note or '',
            'payment_method_id': self.expected_payment_method_id.id,
            'skipped': skipped,
            'lines': lines,
        }

    def action_reorder(self):
        self.ensure_one()
        new, skipped = self._clone_as_draft()
        if skipped:
            new.message_post(body=_('Items not available and skipped: %s', ', '.join(skipped)))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'call.center.order',
            'res_id': new.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_log_complaint(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Log Complaint'),
            'res_model': 'call.center.complaint',
            'view_mode': 'form',
            'target': 'current',
            'context': {'default_order_id': self.id, 'default_partner_id': self.partner_id.id,
                        'default_branch_id': self.branch_id.id},
        }

    def action_view_complaints(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Complaints'),
            'res_model': 'call.center.complaint',
            'view_mode': 'list,form',
            'domain': [('order_id', '=', self.id)],
            'context': {'default_order_id': self.id, 'default_partner_id': self.partner_id.id},
        }

    # ------------------------------------------------------------------
    # Console API (OWL agent console). Every call takes the session token; the employee is
    # always derived from the token, never from the request.
    # ------------------------------------------------------------------
    @api.model
    def _check_branch_allowed(self, session, branch):
        allowed = session.agent_id.branch_ids
        if allowed and branch not in allowed:
            raise AccessError(_('You are not allowed to take orders for %s.', branch.name))

    @api.model
    def console_bootstrap(self, token):
        session = self._console_session(token)
        branches = session.agent_id.allowed_branches()
        currency = self.env.company.currency_id
        return {
            'user': {'id': self.env.uid, 'name': self.env.user.name},
            'agent': {'id': session.agent_id.id, 'name': session.agent_id.name,
                      'start': fields.Datetime.to_string(session.start_datetime)},
            'branches': [b._console_vals() for b in branches],
            'currency': {'symbol': currency.symbol, 'position': currency.position,
                         'decimals': currency.decimal_places},
            'can_cancel': self._cc_user_in_group(self.env.user, GROUP_MANAGER),
            'recent_orders': self._recent_orders(session),
        }

    @api.model
    def _recent_orders(self, session):
        orders = self.search(['|', ('cc_agent_id', '=', session.agent_id.id), ('state', 'in', ACTIVE_STATES)],
                             order='id desc', limit=30)
        return [o._console_summary() for o in orders]

    @api.model
    def console_recent_orders(self, token):
        # passive refresh (polling fallback): must not keep an abandoned session alive
        session = self._console_session(token, touch=False)
        return self._recent_orders(session)

    @api.model
    def _console_partner_vals(self, partner):
        Order = self.env['call.center.order']
        labels = dict(ORDER_STATES)
        addresses = []
        seen = set()
        for addr in partner.child_ids.filtered(lambda c: c.type == 'delivery') | partner:
            text = addr._display_address(without_name=True).replace('\n', ', ')
            if not text or addr.id in seen:
                continue
            seen.add(addr.id)
            addresses.append({'id': addr.id, 'label': addr.name if addr != partner else _('Main address'),
                              'text': text, 'geocoded': bool(addr.partner_latitude or addr.partner_longitude)})
        last_orders = Order.search([('partner_id', '=', partner.id), ('state', '!=', 'draft')], order='id desc', limit=5)
        complaints = self.env['call.center.complaint'].search([('partner_id', '=', partner.id)], order='id desc', limit=5)
        c_labels = dict(self.env['call.center.complaint']._fields['state'].selection)
        return {
            'id': partner.id,
            'name': partner.name,
            'phone': partner.phone or '',
            'alt_phone': partner.call_center_alt_phone or '',
            'note': partner.call_center_note or '',
            'addresses': addresses,
            'order_count': Order.search_count([('partner_id', '=', partner.id), ('state', '!=', 'draft')]),
            'complaint_count': self.env['call.center.complaint'].sudo().search_count(
                [('partner_id', '=', partner.id)]),
            'last_orders': [{
                'id': o.id, 'name': o.name, 'date': fields.Datetime.to_string(o.date_order),
                'state': labels.get(o.state), 'total': o.amount_total, 'branch': o.branch_id.name or '',
                'lines': ', '.join('%g x %s' % (l.qty, l.product_id.display_name) for l in o.line_ids),
            } for o in last_orders],
            'complaints': [{
                'id': c.id, 'name': c.name, 'subject': c.subject, 'state': c_labels.get(c.state),
                'severity': c.severity, 'order': c.order_id.name or '',
            } for c in complaints],
        }

    @api.model
    def console_search(self, token, term):
        self._console_session(token)
        term = (term or '').strip()
        if len(term) < 2:
            return []
        Partner = self.env['res.partner']
        leaves = [('name', 'ilike', term), ('phone', 'ilike', term), ('call_center_alt_phone', 'ilike', term)]
        digits = re.sub(r'\D', '', term)
        if len(digits) >= 6:
            tail = digits[-9:]
            leaves += [('phone', 'ilike', tail), ('call_center_alt_phone', 'ilike', tail)]
        domain = [('type', '=', 'contact')] + ['|'] * (len(leaves) - 1) + leaves
        partners = Partner.search(domain, limit=10)
        return [self._console_partner_vals(p) for p in partners]

    @api.model
    def console_get_customer(self, token, partner_id):
        self._console_session(token)
        return self._console_partner_vals(self.env['res.partner'].browse(int(partner_id)).exists())

    @api.model
    def console_save_customer(self, token, vals):
        self._console_session(token)
        name = (vals.get('name') or '').strip()
        phone = re.sub(r'\D', '', vals.get('phone') or '')
        if not name:
            raise UserError(_('The customer name is required.'))
        if len(phone) < 6:
            raise UserError(_('Enter a valid phone number (digits only, at least 6).'))
        alt_phone = re.sub(r'\D', '', vals.get('alt_phone') or '')
        Partner = self.env['res.partner'].sudo()
        existing = Partner.search([('phone', 'ilike', phone[-9:]), ('type', '=', 'contact')], limit=1)
        if existing:
            raise UserError(_('A customer with this phone already exists: %s', existing.name))
        partner = Partner.create({
            'name': name,
            'phone': phone,
            'call_center_alt_phone': alt_phone or False,
            'call_center_note': vals.get('note') or False,
            'street': (vals.get('street') or '').strip() or False,
            'street2': (vals.get('street2') or '').strip() or False,
            'city': (vals.get('city') or '').strip() or False,
        })
        if partner.street:
            partner._cc_geolocate()
        return self._console_partner_vals(partner)

    @api.model
    def console_save_address(self, token, partner_id, vals):
        self._console_session(token)
        parent = self.env['res.partner'].sudo().browse(int(partner_id or 0)).exists()
        street = (vals.get('street') or '').strip()
        if not parent:
            raise UserError(_('Select the customer first.'))
        if not street:
            raise UserError(_('The street of the address is required.'))
        addr = self.env['res.partner'].sudo().create({
            'parent_id': parent.id,
            'type': 'delivery',
            'name': (vals.get('name') or '').strip() or _('Delivery address'),
            'street': street,
            'street2': (vals.get('street2') or '').strip() or False,
            'city': (vals.get('city') or '').strip() or False,
        })
        addr._cc_geolocate()
        return self._console_partner_vals(parent)

    @api.model
    def console_update_note(self, token, partner_id, note):
        self._console_session(token)
        self.env['res.partner'].sudo().browse(int(partner_id)).write({'call_center_note': note or False})
        return True

    @api.model
    def console_route(self, token, address_partner_id):
        self._console_session(token)
        partner = self.env['res.partner'].browse(int(address_partner_id)).exists()
        if not partner:
            raise UserError(_('Select a delivery address first.'))
        partner._cc_geolocate()
        lat, lng = partner.partner_latitude, partner.partner_longitude
        branch, reason, dist = self.env['call.center.branch'].route_for_coordinates(
            lat, lng, partner._display_address(without_name=True))
        return {
            'branch_id': branch.id, 'branch_name': branch.name or '', 'reason': reason,
            'distance': dist, 'geocoded': bool(lat or lng), 'latitude': lat, 'longitude': lng,
            'delivery_fee': branch._delivery_fee_for(lat, lng, partner._display_address(without_name=True)) if branch else 0.0,
        }

    @api.model
    def console_set_delivery_fee(self, token, order_id, amount):
        self._console_session(token)
        order = self.browse(int(order_id)).exists()
        if not order:
            raise UserError(_('Order not found.'))
        if order.state in ('cancelled', 'delivered'):
            raise UserError(_('A cancelled or delivered order cannot change its delivery fee.'))
        amount = float(amount or 0.0)
        if amount < 0:
            raise UserError(_('The delivery fee cannot be negative. Use 0 to remove it.'))
        order.write({'delivery_fee': amount})
        order._sync_delivery_fee_line()
        order._sync_to_pos_order()
        return order._console_summary()

    @api.model
    def console_get_combo(self, token, product_id, branch_id):
        session = self._console_session(token)
        branch = self.env['call.center.branch'].browse(int(branch_id)).exists()
        product = self.env['product.product'].sudo().browse(int(product_id)).exists()
        if not branch or not product or product.type != 'combo':
            return {'product': {}, 'choices': []}
        self._check_branch_allowed(session, branch)
        availability = branch._availability(product.combo_ids.mapped('combo_item_ids.product_id'))
        choices = []
        for combo in product.combo_ids:
            items = []
            for item in combo.combo_item_ids:
                items.append({
                    'combo_item_id': item.id,
                    'product_id': item.product_id.id,
                    'name': item.product_id.display_name,
                    'extra_price': item.extra_price,
                    'available': not availability.get(item.product_id.id),
                })
            choices.append({'combo_id': combo.id, 'name': combo.name,
                            'qty_free': getattr(combo, 'qty_free', 1),
                            'qty_max': getattr(combo, 'qty_max', 1), 'items': items})
        return {'product': {'id': product.id, 'name': product.display_name,
                            'price': branch.get_product_price(product)},
                'choices': choices}

    @api.model
    def console_get_menu(self, token, branch_id, search='', categ_id=False, offset=0):
        session = self._console_session(token)
        branch = self.env['call.center.branch'].browse(int(branch_id)).exists()
        if not branch:
            return {'items': [], 'next_offset': None, 'categories': []}
        self._check_branch_allowed(session, branch)
        return branch.get_menu(search=search, categ_id=categ_id, offset=int(offset or 0))

    @api.model
    def console_get_payment_methods(self, token, branch_id, order_type='delivery'):
        self._console_session(token)
        branch = self.env['call.center.branch'].browse(int(branch_id)).exists()
        if not branch:
            return []
        Method = self.env['pos.payment.method'].sudo()
        methods = branch._get_target_pos_configs(order_type).mapped('payment_method_ids')
        if not methods:
            methods = Method.search([('company_id', '=', branch.company_id.id)])
        return [{'id': m.id, 'name': m.name} for m in methods]

    @api.model
    def console_quote(self, token, branch_id, order_type, partner_id, lines, delivery_fee=None):
        """Totals including tax, computed exactly like the register will charge them."""
        self._console_session(token)
        branch = self.env['call.center.branch'].browse(int(branch_id or 0)).exists()
        partner = self.env['res.partner'].browse(int(partner_id or 0)).exists()
        config = branch._get_target_pos_configs(order_type)[:1].sudo() if branch else self.env['pos.config']
        result, totals = [], {'untaxed': 0.0, 'tax': 0.0, 'total': 0.0}
        for item in lines or []:
            product = self.env['product.product'].sudo().browse(int(item['product_id'])).exists()
            if not product:
                continue
            price = branch.get_product_price(product) if branch else product.lst_price
            if product.type == 'combo':
                combo_result = self.with_context(branch_id=branch.id)._combo_prices(product,
                                                                                  float(item.get('qty') or 1.0),
                                                                                  item.get('combos') or [])
                combo_total = {'untaxed': 0.0, 'tax': 0.0, 'total': 0.0}
                for combo_item, combo_qty, combo_price in combo_result:
                    amounts = self._cc_tax_amounts(config, self.env.company, partner,
                                                   combo_item.product_id, combo_price, combo_qty)
                    combo_total['untaxed'] += amounts['untaxed']
                    combo_total['tax'] += amounts['tax']
                    combo_total['total'] += amounts['total']
                result.append({'product_id': product.id, 'price': price, 'qty': float(item.get('qty') or 1.0),
                               'combo': True,
                               'untaxed': combo_total['untaxed'], 'tax': combo_total['tax'],
                               'total': combo_total['total']})
                for key in totals:
                    totals[key] += combo_total[key]
                continue
            amounts = self._cc_tax_amounts(config, self.env.company, partner, product, price,
                                           float(item.get('qty') or 1.0))
            result.append({'product_id': product.id, 'price': price, 'untaxed': amounts['untaxed'],
                           'tax': amounts['tax'], 'total': amounts['total']})
            for key in totals:
                totals[key] += amounts[key]
        fee = 0.0
        if order_type == 'delivery':
            if delivery_fee is not None:
                fee = max(0.0, float(delivery_fee))
            elif branch:
                # Partner address coordinates are supplied by the caller's routed context.
                partner_address = partner._display_address(without_name=True) if partner else ''
                fee = branch._delivery_fee_for(partner.partner_latitude, partner.partner_longitude,
                                               partner_address)
            if fee:
                product = branch.delivery_product_id if branch and branch.delivery_product_id else \
                    self.env['product.product'].sudo().browse(int(
                        self.env['ir.config_parameter'].sudo().get_param('call_center.delivery_product_id', '0') or 0))
                if product:
                    amounts = self._cc_tax_amounts(config, self.env.company, partner, product, fee, 1.0)
                    totals['untaxed'] += amounts['untaxed']
                    totals['tax'] += amounts['tax']
                    totals['total'] += amounts['total']
                    result.append({'delivery_fee': True, 'product_id': product.id, 'price': fee,
                                   'untaxed': amounts['untaxed'], 'tax': amounts['tax'], 'total': amounts['total']})
        totals = {key: branch.currency_id.round(value) if branch and branch.currency_id else value
                  for key, value in totals.items()}
        return {'lines': result, 'totals': totals, 'delivery_fee': fee}

    @api.model
    def console_check_cart(self, token, branch_id, product_ids):
        """Which cart products the branch cannot sell (and the current price of the others)."""
        self._console_session(token)
        branch = self.env['call.center.branch'].browse(int(branch_id or 0)).exists()
        products = self.env['product.product'].sudo().browse([int(i) for i in product_ids or []]).exists()
        blocked = branch._availability(products) if branch else {}
        return {
            'unavailable': {str(pid): reason for pid, reason in blocked.items() if reason},
            'prices': {str(p.id): branch.get_product_price(p) for p in products if branch},
        }

    @api.model
    def console_create_order(self, token, data):
        session = self._console_session(token)
        partner = self.env['res.partner'].browse(int(data.get('partner_id') or 0)).exists()
        if not partner:
            raise UserError(_('Select or create a customer first.'))
        if not data.get('lines'):
            raise UserError(_('The cart is empty.'))
        branch = self.env['call.center.branch'].browse(int(data.get('branch_id') or 0)).exists()
        if not branch:
            raise UserError(_('Choose the receiving branch.'))
        self._check_branch_allowed(session, branch)
        order_type = data.get('order_type') or 'delivery'
        delivery_partner = self.env['res.partner'].browse(int(data.get('delivery_partner_id') or 0)).exists()
        suggested = int(data.get('suggested_branch_id') or 0) or branch.id
        scheduled = bool(data.get('is_scheduled'))
        call = self.env['call.center.call'].browse(int(data.get('call_id') or 0)).exists()
        vals = {
            'partner_id': partner.id,
            'phone': data.get('phone') or partner.phone,
            'order_type': order_type,
            'delivery_partner_id': delivery_partner.id if order_type == 'delivery' else False,
            'branch_id': branch.id,
            'suggested_branch_id': suggested,
            'override_reason': (data.get('override_reason') or '').strip() or False,
            'expected_payment_method_id': int(data.get('payment_method_id') or 0) or False,
            'internal_note': data.get('internal_note') or False,
            'customer_note': data.get('customer_note') or False,
            'is_scheduled': scheduled,
            'scheduled_datetime': data.get('scheduled_datetime') if scheduled else False,
            'call_id': call.id if call and call.agent_session_id == session else False,
            'latitude': data.get('latitude') or 0.0,
            'longitude': data.get('longitude') or 0.0,
            'route_note': data.get('route_note') or False,
            'delivery_fee': float(data.get('delivery_fee') or 0.0) if order_type == 'delivery' else 0.0,
            'agent_id': self.env.uid,
            'cc_agent_id': session.agent_id.id,
            'agent_session_id': session.id,
        }
        lines = []
        for item in data['lines']:
            product = self.env['product.product'].sudo().browse(int(item['product_id'])).exists()
            if not product:
                continue
            if product.type == 'combo':
                parent_vals = {'product_id': product.id, 'qty': float(item.get('qty') or 1.0),
                               'price_unit': 0.0, 'note': item.get('note') or False}
                combo_selection = item.get('combos') or []
                # Temporary order needed for the shared pricing helper.
                temp_order = self.new({'branch_id': branch.id, 'order_type': order_type,
                                       'partner_id': partner.id, 'company_id': branch.company_id.id})
                combo_prices = temp_order._combo_prices(product, float(item.get('qty') or 1.0),
                                                        combo_selection)
                parent_vals['combo_line_ids'] = [(0, 0, {
                    'product_id': combo_item.product_id.id,
                    'qty': combo_qty,
                    'price_unit': combo_price,
                    'combo_item_id': combo_item.id,
                    'note': item.get('note') or False,
                }) for combo_item, combo_qty, combo_price in combo_prices]
                lines.append((0, 0, parent_vals))
                continue
            lines.append((0, 0, {
                'product_id': product.id,
                'qty': float(item.get('qty') or 1.0),
                'price_unit': branch.get_product_price(product),
                'note': item.get('note') or False,
            }))
        if not lines:
            raise UserError(_('The cart is empty.'))
        order = self.create(dict(vals, line_ids=lines))
        order._sync_delivery_fee_line()
        order.action_confirm()
        if order.call_id and order.call_id.state != 'done':
            order.call_id.sudo().write({'outcome': 'order'})
        return order._console_summary()

    @api.model
    def console_retry_push(self, token, order_id):
        """Send again an order whose POS push failed (for instance after the POS order was deleted)."""
        self._console_session(token)
        order = self.browse(int(order_id)).exists()
        if not order or order.state in ('draft', 'cancelled', 'delivered'):
            raise UserError(_('This order cannot be sent to the POS.'))
        order.action_retry_push()
        return order._console_summary()

    @api.model
    def console_repeat_last_order(self, token, partner_id):
        """Cart data of the last order. Nothing is created: the order is created when it is submitted."""
        self._console_session(token)
        partner = self.env['res.partner'].browse(int(partner_id)).exists()
        last = partner._last_call_center_order()
        if not last:
            raise UserError(_('This customer has no previous orders.'))
        return last._clone_data()


class CallCenterOrderLine(models.Model):
    _name = 'call.center.order.line'
    _description = 'Call Center Order Line'
    _order = 'id'

    order_id = fields.Many2one('call.center.order', string='Order', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', string='Product', required=True,
                                 domain="[('available_in_pos', '=', True)]")
    description = fields.Text(string='Description', compute='_compute_description')
    qty = fields.Float(string='Quantity', default=1.0, digits='Product Unit', required=True)
    price_unit = fields.Float(string='Unit Price', digits='Product Price')
    subtotal = fields.Monetary(string='Subtotal (before tax)', compute='_compute_amounts', store=True,
                               currency_field='currency_id')
    tax_amount = fields.Monetary(string='Tax', compute='_compute_amounts', store=True, currency_field='currency_id')
    total = fields.Monetary(string='Total (incl. tax)', compute='_compute_amounts', store=True,
                            currency_field='currency_id')
    currency_id = fields.Many2one(related='order_id.currency_id')
    note = fields.Char(string='Line Note')
    branch_id = fields.Many2one(related='order_id.branch_id')
    is_delivery_fee = fields.Boolean(string='Delivery Fee Line', default=False)
    combo_parent_id = fields.Many2one('call.center.order.line', string='Combo Parent',
                                      ondelete='cascade', index=True)
    combo_line_ids = fields.One2many('call.center.order.line', 'combo_parent_id', string='Combo Lines')
    combo_item_id = fields.Many2one('product.combo.item', string='Combo Item', ondelete='restrict')

    @api.depends('qty', 'price_unit', 'product_id', 'order_id.branch_id', 'order_id.order_type',
                 'order_id.partner_id', 'order_id.company_id')
    def _compute_amounts(self):
        configs = {}
        for line in self:
            order = line.order_id
            if not line.product_id or not order:
                line.subtotal = line.tax_amount = line.total = 0.0
                continue
            if line.combo_line_ids:
                line.subtotal = sum(line.combo_line_ids.mapped('subtotal'))
                line.tax_amount = sum(line.combo_line_ids.mapped('tax_amount'))
                line.total = sum(line.combo_line_ids.mapped('total'))
                continue
            key = order.id or id(order)
            if key not in configs:
                configs[key] = order._tax_config()
            amounts = order._cc_tax_amounts(configs[key], order.company_id, order.partner_id, line.product_id,
                                            line.price_unit, line.qty)
            line.subtotal = amounts['untaxed']
            line.tax_amount = amounts['tax']
            line.total = amounts['total']

    @api.depends('product_id', 'order_id.branch_id')
    def _compute_description(self):
        for line in self:
            text = ''
            if line.product_id:
                branch_line = line.order_id.branch_id._branch_line(line.product_id) if line.order_id.branch_id else False
                text = (branch_line.description if branch_line and branch_line.description else '') \
                    or get_product_description(line.product_id.sudo())
            line.description = text

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            branch = self.order_id.branch_id
            self.price_unit = branch.get_product_price(self.product_id) if branch else self.product_id.lst_price

    @api.constrains('qty')
    def _check_qty(self):
        for line in self:
            if line.qty <= 0:
                raise ValidationError(_('The quantity must be positive.'))

    @api.constrains('is_delivery_fee')
    def _check_single_delivery_fee(self):
        for line in self:
            if line.is_delivery_fee:
                count = line.order_id.line_ids.filtered('is_delivery_fee').mapped('id')
                if len(set(count)) > 1:
                    raise ValidationError(_('An order can have only one delivery fee line.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'price_unit' not in vals and vals.get('product_id') and vals.get('order_id'):
                order = self.env['call.center.order'].browse(vals['order_id'])
                product = self.env['product.product'].browse(vals['product_id'])
                vals['price_unit'] = order.branch_id.get_product_price(product) if order.branch_id else product.lst_price
        lines = super().create(vals_list)
        lines._check_order_editable()
        return lines

    def write(self, vals):
        if not self.env.context.get('cc_internal') and any(l.combo_parent_id for l in self):
            raise UserError(_('Combo component lines cannot be edited on their own.'))
        old_combo_qty = {line.id: line.qty for line in self} if 'qty' in vals else {}
        res = super().write(vals)
        if 'qty' in vals and not self.env.context.get('cc_internal'):
            for parent in self.filtered(lambda l: l.combo_line_ids):
                old_qty = old_combo_qty.get(parent.id, 1.0) or 1.0
                factor = parent.qty / old_qty
                for child in parent.combo_line_ids:
                    if child.combo_item_id:
                        child.with_context(cc_internal=True).write({'qty': child.qty * factor})
        if {'product_id', 'qty', 'price_unit'} & set(vals):
            self._check_order_editable()
            for line in self:
                if line.is_delivery_fee:
                    line.order_id.write({'delivery_fee': line.price_unit})
                elif line.combo_line_ids or line.combo_parent_id:
                    line.order_id._sync_to_pos_order()
        return res

    def unlink(self):
        if not self.env.context.get('cc_internal') and any(l.combo_parent_id for l in self):
            raise UserError(_('Combo component lines cannot be deleted on their own.'))
        self._check_order_editable()
        return super().unlink()

    def _check_order_editable(self):
        if self.env.su or self.env.context.get('cc_internal'):
            return
        for line in self:
            if line.order_id.state != 'draft':
                raise UserError(_('Items can only be changed while the order is a draft.'))
