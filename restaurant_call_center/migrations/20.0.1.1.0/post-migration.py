# -*- coding: utf-8 -*-
"""20.0.1.1.0 - data repairs.

A. ``pos.order.internal_note`` is parsed with JSON.parse by the POS front end (a JSON array of notes).
   Older versions of this module wrote the plain-text call-center note there, which blanks the screen of
   every session that loads such an order. Every value that is not a valid JSON array is cleared; the
   notes stay readable in the "Call Center" section of the POS order form.
D7. Queued orders get the reason they are waiting.
"""
import json
import logging

_logger = logging.getLogger(__name__)


def _valid_note(value):
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return False
    return isinstance(parsed, list) and all(
        isinstance(item, str) or (isinstance(item, dict) and isinstance(item.get('text', ''), str))
        for item in parsed)


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT id, internal_note FROM pos_order WHERE internal_note IS NOT NULL AND internal_note != ''")
    bad = [row[0] for row in cr.fetchall() if not _valid_note(row[1])]
    if bad:
        cr.execute("UPDATE pos_order SET internal_note = NULL WHERE id IN %s", (tuple(bad),))
    _logger.info('restaurant_call_center: cleared %d POS order(s) with a non-JSON internal note', len(bad))

    cr.execute("""
        UPDATE call_center_order
           SET queue_reason = CASE WHEN is_scheduled THEN 'scheduled' ELSE 'no_session' END
         WHERE push_state = 'queued' AND queue_reason IS NULL
    """)
