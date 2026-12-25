# -*- coding: utf-8 -*-
"""20.0.1.1.0 - D11: ``payment_method_id`` becomes ``expected_payment_method_id``.

The column and the field metadata are renamed before the ORM loads the new model so that the
data (and the chatter tracking values) of existing orders are kept.
"""
import logging

_logger = logging.getLogger(__name__)


def _column_exists(cr, table, column):
    cr.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s", (table, column))
    return bool(cr.fetchone())


def migrate(cr, version):
    if not version:
        return
    if _column_exists(cr, 'call_center_order', 'payment_method_id') \
            and not _column_exists(cr, 'call_center_order', 'expected_payment_method_id'):
        cr.execute("ALTER TABLE call_center_order RENAME COLUMN payment_method_id TO expected_payment_method_id")
        cr.execute("""
            UPDATE ir_model_fields SET name = 'expected_payment_method_id'
             WHERE model = 'call.center.order' AND name = 'payment_method_id'
        """)
        cr.execute("""
            UPDATE ir_model_data SET name = 'field_call_center_order__expected_payment_method_id'
             WHERE module = 'restaurant_call_center' AND model = 'ir.model.fields'
               AND name = 'field_call_center_order__payment_method_id'
        """)
        _logger.info('restaurant_call_center: renamed payment_method_id to expected_payment_method_id')
