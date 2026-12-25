# -*- coding: utf-8 -*-
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Type = env['call.center.complaint.type'].sudo()
    data = [
        ('late_delivery', 'Late Delivery', 'high', 10),
        ('wrong_order', 'Wrong Order', 'high', 20),
        ('missing_item', 'Missing Item', 'high', 30),
        ('cold_bad_food', 'Cold or Bad Food', 'high', 40),
        ('rude_staff', 'Rude Staff', 'medium', 50),
        ('billing_price', 'Billing or Price', 'medium', 60),
        ('delivery_fee', 'Delivery Fee', 'medium', 70),
        ('address_zone', 'Address or Zone', 'medium', 80),
        ('repeated_complaint', 'Repeated Complaint', 'critical', 90),
        ('other', 'Other', 'medium', 100),
    ]
    for code, name, severity, sequence in data:
        rec = Type.search([('code', '=', code)], limit=1)
        if not rec:
            rec = Type.create({'name': name, 'code': code, 'default_severity': severity,
                               'sequence': sequence, 'is_other': code == 'other'})
    other = Type.search([('code', '=', 'other')], limit=1)
    cr.execute("ALTER TABLE call_center_complaint ADD COLUMN IF NOT EXISTS type_id integer")
    if other:
        cr.execute("UPDATE call_center_complaint SET type_id = %s WHERE type_id IS NULL", (other.id,))
        cr.execute("ALTER TABLE call_center_complaint ALTER COLUMN type_id SET NOT NULL")
    cr.execute("SELECT id FROM call_center_order_line WHERE product_id IN "
               "(SELECT id FROM product_product WHERE type = 'combo')")
    combo_ids = [row[0] for row in cr.fetchall()]
    if combo_ids:
        _logger.warning('Existing combo call-center lines left untouched: %s', combo_ids)
    cr.execute("SELECT count(*) FROM call_center_complaint")
    count = cr.fetchone()[0]
    _logger.info('Call-center complaint migration set other type on %s complaint(s).', count)
