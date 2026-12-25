# -*- coding: utf-8 -*-
import json
import logging

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .utils import get_product_description, haversine_km, is_stock_tracked, point_in_polygon

_logger = logging.getLogger(__name__)

ACTIVE_ORDER_STATES = ('taken', 'preparing', 'ready', 'out_for_delivery')


class CallCenterBranch(models.Model):
    _name = 'call.center.branch'
    _description = 'Call Center Branch'
    _inherit = ['mail.thread']
    _order = 'sequence, name'

    name = fields.Char(string='Branch', required=True, translate=True, tracking=True)
    code = fields.Char(string='Code')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda self: self.env.company)
    warehouse_id = fields.Many2one('stock.warehouse', string='Warehouse',
                                   domain="[('company_id', '=', company_id)]",
                                   help='Stock quantities shown to agents are computed on this warehouse.')
    partner_id = fields.Many2one('res.partner', string='Branch Address')
    phone = fields.Char(string='Phone')
    latitude = fields.Float(string='Latitude', digits=(10, 7))
    longitude = fields.Float(string='Longitude', digits=(10, 7))
    delivery_radius_km = fields.Float(string='Default Delivery Radius (km)', default=5.0,
                                      help='Used when the branch has no delivery zone defined.')
    zone_ids = fields.One2many('call.center.zone', 'branch_id', string='Delivery Zones')
    open_from = fields.Float(string='Opens At', default=9.0)
    open_to = fields.Float(string='Closes At', default=23.0,
                           help='Same value for both = open 24h. Closing before opening = overnight.')
    tz = fields.Char(string='Timezone', default=lambda self: self.env.user.tz or 'Africa/Cairo')
    hide_out_of_stock = fields.Boolean(
        string='Hide Out-of-Stock Items', default=True,
        help='Hide stock-tracked products whose available quantity is zero or less in this branch warehouse.')
    manager_user_ids = fields.Many2many('res.users', 'call_center_branch_manager_rel', 'branch_id', 'user_id',
                                        string='Branch Managers')
    user_ids = fields.Many2many('res.users', 'call_center_branch_user_rel', 'branch_id', 'user_id',
                                string='Branch Staff')
    pos_config_ids = fields.One2many('pos.config', 'call_center_branch_id', string='POS Registers')
    delivery_fee = fields.Monetary(string='Fallback Delivery Fee', default=0.0,
                                   currency_field='currency_id')
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    delivery_product_id = fields.Many2one('product.product', string='Delivery Fee Product',
                                          domain="[('available_in_pos', '=', True), ('sale_ok', '=', True)]")
    product_line_ids = fields.One2many(
        'call.center.branch.product', 'branch_id', string='Branch Menu',
        help='Products sold by this branch with their branch price. IMPORTANT: when this list is empty the '
             'branch sells EVERY product available in the POS; the branch is only restricted once at least '
             'one line exists.')
    open_order_count = fields.Integer(compute='_compute_open_order_count', string='Open Orders')
    is_open_now = fields.Boolean(compute='_compute_is_open_now', string='Open Now')

    @api.constrains('latitude', 'longitude')
    def _check_coordinates(self):
        for rec in self:
            if not -90 <= rec.latitude <= 90 or not -180 <= rec.longitude <= 180:
                raise ValidationError(_('Invalid branch coordinates.'))

    def _compute_open_order_count(self):
        counts = {}
        if self.ids:
            orders = self.env['call.center.order'].sudo().search(
                [('branch_id', 'in', self.ids), ('state', 'in', ACTIVE_ORDER_STATES)])
            for order in orders:
                counts[order.branch_id.id] = counts.get(order.branch_id.id, 0) + 1
        for rec in self:
            rec.open_order_count = counts.get(rec.id, 0)

    def _compute_is_open_now(self):
        for rec in self:
            rec.is_open_now = rec.is_open_at()

    # ------------------------------------------------------------------
    # Opening hours
    # ------------------------------------------------------------------
    def _local_hour(self, when=None):
        self.ensure_one()
        when = when or fields.Datetime.now()
        try:
            tz = pytz.timezone(self.tz or 'UTC')
        except pytz.UnknownTimeZoneError:
            tz = pytz.utc
        if when.tzinfo is None:
            when = pytz.utc.localize(when)
        local = when.astimezone(tz)
        return local.hour + local.minute / 60.0

    def is_open_at(self, when=None):
        self.ensure_one()
        if self.open_from == self.open_to:
            return True
        hour = self._local_hour(when)
        if self.open_from < self.open_to:
            return self.open_from <= hour < self.open_to
        return hour >= self.open_from or hour < self.open_to

    def _hours_until_close(self, when=None):
        self.ensure_one()
        if self.open_from == self.open_to:
            return 24.0
        hour = self._local_hour(when)
        return (self.open_to - hour) % 24 or 24.0

    # ------------------------------------------------------------------
    # Geography & routing
    # ------------------------------------------------------------------
    def action_geolocate(self):
        for rec in self:
            partner = rec.partner_id
            if not partner:
                raise ValidationError(_('Set a branch address (contact) first.'))
            partner._cc_geolocate()
            if partner.partner_latitude or partner.partner_longitude:
                rec.write({'latitude': partner.partner_latitude, 'longitude': partner.partner_longitude})
        return True

    def _covers(self, lat, lng, address_text=''):
        """True when the delivery area of the branch contains the point/address."""
        self.ensure_one()
        zones = self.zone_ids
        if zones:
            return any(zone.contains(lat, lng, address_text) for zone in zones)
        if lat and lng and self.latitude and self.longitude and self.delivery_radius_km:
            return haversine_km(lat, lng, self.latitude, self.longitude) <= self.delivery_radius_km
        return False

    def _covering_zone(self, lat, lng, address_text=''):
        self.ensure_one()
        for zone in self.zone_ids:
            if zone.contains(lat, lng, address_text):
                return zone
        return self.env['call.center.zone']

    def _delivery_fee_for(self, lat, lng, address_text=''):
        self.ensure_one()
        zone = self._covering_zone(lat, lng, address_text)
        if zone:
            return zone.delivery_fee
        return self.delivery_fee or 0.0

    def _distance_to(self, lat, lng):
        self.ensure_one()
        if lat and lng and self.latitude and self.longitude:
            return haversine_km(lat, lng, self.latitude, self.longitude)
        return None

    @api.model
    def route_for_coordinates(self, lat, lng, address_text='', when=None):
        """Return (branch, reason, distance_km) for a delivery point.

        1. Branches whose delivery zone contains the point (open ones preferred).
        2. Tie-break by distance (default), load or remaining open hours.
        3. Fallback: nearest open branch, then nearest branch.
        """
        branches = self.search([('company_id', 'in', self.env.companies.ids)])
        if not branches:
            return self.browse(), _('No branch is configured.'), None
        when = when or fields.Datetime.now()
        tiebreak = self.env['ir.config_parameter'].sudo().get_str('call_center.routing_tiebreak', 'distance')

        candidates = branches.filtered(lambda b: b._covers(lat, lng, address_text))
        if candidates:
            pool = candidates.filtered(lambda b: b.is_open_at(when)) or candidates
            reason = _('Delivery zone match')
        else:
            pool = branches.filtered(lambda b: b.is_open_at(when)) or branches
            reason = _('Nearest open branch (no delivery zone contains the address)')

        Order = self.env['call.center.order'].sudo()
        load = {b.id: Order.search_count([('branch_id', '=', b.id), ('state', 'in', ACTIVE_ORDER_STATES)])
                for b in pool}

        def sort_key(branch):
            dist = branch._distance_to(lat, lng)
            dist = 1e9 if dist is None else dist
            if tiebreak == 'load':
                return (load[branch.id], dist, branch.sequence)
            if tiebreak == 'hours':
                return (-branch._hours_until_close(when), dist, branch.sequence)
            return (dist, load[branch.id], branch.sequence)

        best = min(pool, key=sort_key)
        if len(pool) > 1 and candidates:
            reason = _('%(reason)s (tie-break: %(rule)s)', reason=reason, rule=tiebreak)
        if not best.is_open_at(when):
            reason = _('%s - branch is currently closed', reason)
        return best, reason, best._distance_to(lat, lng)

    # ------------------------------------------------------------------
    # POS registers
    # ------------------------------------------------------------------
    def _get_target_pos_configs(self, order_type=None):
        """Registers designated for call-center orders (with graceful fallbacks)."""
        self.ensure_one()
        Config = self.env['pos.config'].sudo()
        configs = Config.search([('call_center_branch_id', '=', self.id),
                                 ('is_call_center_register', '=', True)])
        if order_type:
            configs = configs.filtered(lambda c: c.call_center_channel in ('both', order_type))
        if not configs and self.warehouse_id and 'picking_type_id' in Config._fields:
            configs = Config.search([('picking_type_id.warehouse_id', '=', self.warehouse_id.id)])
        return configs

    # ------------------------------------------------------------------
    # Menu, prices & stock
    # ------------------------------------------------------------------
    def _branch_line(self, product):
        self.ensure_one()
        return self.product_line_ids.filtered(lambda l: l.product_id == product)[:1]

    def get_product_price(self, product):
        self.ensure_one()
        line = self._branch_line(product)
        if line and line.price > 0:
            return line.price
        return product.lst_price

    def _stock_for(self, products):
        """Return {product_id: (on_hand, available)} computed on the branch warehouse."""
        self.ensure_one()
        result = {}
        wh = self.warehouse_id
        prods = products.sudo()
        if wh:
            prods = prods.with_context(warehouse_id=wh.id)
        for p in prods:
            result[p.id] = (p.qty_available, p.free_qty)
        return result

    def _menu_domain(self, search='', categ_id=None):
        self.ensure_one()
        domain = [('available_in_pos', '=', True), ('sale_ok', '=', True),
                  '|', ('company_id', '=', False), ('company_id', '=', self.company_id.id)]
        lines = self.product_line_ids
        if lines:
            allowed = lines.filtered(lambda l: l.is_available and not l.is_86).mapped('product_id')
            domain.append(('id', 'in', allowed.ids))
        if search:
            domain += ['|', ('name', 'ilike', search), ('default_code', 'ilike', search)]
        if categ_id:
            domain.append(('pos_categ_ids', 'in', [int(categ_id)]))
        return domain

    def get_menu_categories(self):
        """POS categories that really contain a product of this branch menu."""
        self.ensure_one()
        products = self.env['product.product'].sudo().search(self._menu_domain())
        return [{'id': c.id, 'name': c.name} for c in products.mapped('pos_categ_ids').sorted('name')]

    def _availability(self, products, check_stock=True):
        """{product_id: reason or False}. An empty branch menu sells every product (see field help)."""
        self.ensure_one()
        result = {}
        lines = self.product_line_ids
        stock = self._stock_for(products) if (check_stock and self.hide_out_of_stock) else {}
        for product in products:
            reason = False
            if lines:
                line = self._branch_line(product)
                if not line or not line.is_available:
                    reason = 'not_sold'
                elif line.is_86:
                    reason = 'is_86'
            if not reason and stock and is_stock_tracked(product.sudo()) and stock.get(product.id, (0, 0))[1] <= 0:
                reason = 'out_of_stock'
            result[product.id] = reason
        return result

    def get_menu(self, search='', categ_id=None, offset=0, limit=100):
        """One page of the branch menu: never truncated silently, ``next_offset`` tells when more exist."""
        self.ensure_one()
        Product = self.env['product.product'].sudo()
        ids = Product.search(self._menu_domain(search, categ_id), order='name').ids
        items, pos = [], offset
        while pos < len(ids) and len(items) < limit:
            chunk = Product.browse(ids[pos:pos + limit])
            pos += len(chunk)
            stock = self._stock_for(chunk)
            for product in chunk:
                on_hand, free = stock.get(product.id, (0.0, 0.0))
                tracked = is_stock_tracked(product)
                if tracked and self.hide_out_of_stock and free <= 0:
                    continue
                line = self._branch_line(product)
                description = (line.description if line and line.description else '') or get_product_description(product)
                items.append({
                    'id': product.id,
                    'name': product.display_name,
                    'code': product.default_code or '',
                    'price': self.get_product_price(product),
                    'description': description,
                    'tracked': tracked,
                    'qty_available': on_hand,
                    'free_qty': free,
                    'in_stock': (free > 0) if tracked else True,
                    'categories': ', '.join(product.pos_categ_ids.mapped('name')),
                    'is_combo': product.type == 'combo',
                })
        return {
            'items': items,
            'next_offset': pos if pos < len(ids) else None,
            'total': len(ids),
            'categories': self.get_menu_categories() if not offset and not search and not categ_id else None,
        }

    def _console_vals(self):
        self.ensure_one()
        return {
            'id': self.id,
            'name': self.name,
            'is_open': self.is_open_at(),
            'open_orders': self.open_order_count,
            'phone': self.phone or '',
            'warehouse': self.warehouse_id.name or '',
        }


class CallCenterZone(models.Model):
    _name = 'call.center.zone'
    _description = 'Call Center Delivery Zone'
    _order = 'sequence, name'

    name = fields.Char(string='Zone', required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    branch_id = fields.Many2one('call.center.branch', string='Branch', required=True, ondelete='cascade')
    radius_km = fields.Float(string='Radius (km)', help='0 = use the branch default radius.')
    center_latitude = fields.Float(string='Center Latitude', digits=(10, 7),
                                   help='Empty = branch latitude.')
    center_longitude = fields.Float(string='Center Longitude', digits=(10, 7),
                                    help='Empty = branch longitude.')
    polygon = fields.Text(string='Polygon (JSON)',
                          help='Optional boundary as JSON list of [lat, lng] pairs, e.g. [[30.0,31.2],[30.1,31.2],[30.1,31.3]]. '
                               'Takes precedence over the radius.')
    keywords = fields.Char(string='Area Keywords',
                           help='Comma separated area/district names matched against the address text.')
    delivery_fee = fields.Monetary(string='Delivery Fee', currency_field='currency_id', default=0.0)
    currency_id = fields.Many2one(related='branch_id.currency_id', string='Currency')

    def _get_polygon(self):
        self.ensure_one()
        if not self.polygon:
            return []
        try:
            data = json.loads(self.polygon)
            return [[float(p[0]), float(p[1])] for p in data]
        except (ValueError, TypeError, IndexError):
            return []

    @api.constrains('polygon')
    def _check_polygon(self):
        for rec in self:
            if rec.polygon:
                try:
                    data = json.loads(rec.polygon)
                    if not isinstance(data, list) or len(data) < 3:
                        raise ValueError
                    for p in data:
                        float(p[0]), float(p[1])
                except (ValueError, TypeError, IndexError):
                    raise ValidationError(_('The polygon must be a JSON list of at least 3 [lat, lng] pairs.'))

    def contains(self, lat, lng, address_text=''):
        self.ensure_one()
        if lat and lng:
            poly = self._get_polygon()
            if poly:
                if point_in_polygon(lat, lng, poly):
                    return True
            else:
                c_lat = self.center_latitude or self.branch_id.latitude
                c_lng = self.center_longitude or self.branch_id.longitude
                radius = self.radius_km or self.branch_id.delivery_radius_km
                if c_lat and c_lng and radius and haversine_km(lat, lng, c_lat, c_lng) <= radius:
                    return True
        if address_text and self.keywords:
            text = address_text.lower()
            return any(k.strip().lower() in text for k in self.keywords.split(',') if k.strip())
        return False


class CallCenterBranchProduct(models.Model):
    _name = 'call.center.branch.product'
    _description = 'Call Center Branch Menu Item'
    _order = 'branch_id, product_id'

    branch_id = fields.Many2one('call.center.branch', string='Branch', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', string='Product', required=True, ondelete='cascade',
                                 domain="[('available_in_pos', '=', True)]")
    company_id = fields.Many2one(related='branch_id.company_id', store=True)
    price = fields.Float(string='Branch Price', digits='Product Price',
                         help='0 = use the product sales price.')
    is_available = fields.Boolean(string='Sold in Branch', default=True)
    is_86 = fields.Boolean(string="86'd (Out of Stock)", help='Temporarily hide this item for the branch.')
    description = fields.Text(string='Branch Description',
                              help='Overrides the product description in the call-center catalog.')
    product_description = fields.Text(string='Product Description', compute='_compute_product_description')
    qty_available = fields.Float(string='On Hand', compute='_compute_qty', digits='Product Unit')
    free_qty = fields.Float(string='Available', compute='_compute_qty', digits='Product Unit')

    @api.constrains('branch_id', 'product_id')
    def _check_unique(self):
        for rec in self:
            if self.search_count([('branch_id', '=', rec.branch_id.id), ('product_id', '=', rec.product_id.id),
                                  ('id', '!=', rec.id)]):
                raise ValidationError(_('This product is already on the branch menu.'))

    @api.depends('product_id', 'description')
    def _compute_product_description(self):
        for rec in self:
            rec.product_description = rec.description or get_product_description(rec.product_id.sudo())

    @api.depends('product_id', 'branch_id.warehouse_id')
    def _compute_qty(self):
        for rec in self:
            stock = rec.branch_id._stock_for(rec.product_id) if rec.product_id and rec.branch_id else {}
            on_hand, free = stock.get(rec.product_id.id, (0.0, 0.0))
            rec.qty_available = on_hand
            rec.free_qty = free
