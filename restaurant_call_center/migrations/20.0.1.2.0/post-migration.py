# -*- coding: utf-8 -*-
"""20.0.1.2.0 - data repairs left by 20.0.1.1.0 (idempotent, batched, logged).

1. Internal-note recovery, scoped to call-center orders only. ``pos.order.internal_note`` is parsed as JSON
   by the POS front end, so a plain-text value there blanks the screen. For POS orders that belong to this
   module, a non-JSON value is copied to the call-center order (when its own internal note is empty), a
   chatter message says so, and the POS field is cleared. POS orders with no call-center link, and valid
   JSON values, are never touched.
2. Employee backfill: ``cc_agent_id`` of existing calls and orders is filled from the old agent user.
"""
import json
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)
BATCH = 500
NOTE_LIMIT = 2000


def _valid_note(value):
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return False
    return isinstance(parsed, list) and all(
        isinstance(item, str) or (isinstance(item, dict) and isinstance(item.get('text', ''), str))
        for item in parsed)


def _recover_internal_notes(env):
    cr = env.cr
    cleared, recovered, ids_seen = 0, 0, []
    last_id = 0
    while True:
        cr.execute("""
            SELECT p.id, p.internal_note, c.id, c.internal_note
              FROM pos_order p
              JOIN call_center_order c ON c.id = p.call_center_order_id
             WHERE p.internal_note IS NOT NULL AND p.internal_note != '' AND p.id > %s
             ORDER BY p.id LIMIT %s
        """, (last_id, BATCH))
        rows = cr.fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        for pos_id, note, cc_id, cc_note in rows:
            if _valid_note(note):
                continue
            if not (cc_note or '').strip():
                order = env['call.center.order'].browse(cc_id)
                order.with_context(cc_internal=True).write({'internal_note': note[:NOTE_LIMIT]})
                order.message_post(body=env._('The internal note was recovered from the POS order field, '
                                              'which the POS cannot display (it is not valid JSON).'))
                recovered += 1
            cr.execute("UPDATE pos_order SET internal_note = NULL WHERE id = %s", (pos_id,))
            cleared += 1
            if len(ids_seen) < 100:
                ids_seen.append(pos_id)
        cr.commit()
    _logger.info('restaurant_call_center 20.0.1.2.0: cleared the internal note of %d call-center POS order(s), '
                 'recovered %d note(s); first ids: %s', cleared, recovered, ids_seen)


def _backfill_employees(env):
    cr = env.cr
    for table in ('call_center_call', 'call_center_order'):
        matched, ambiguous_users, unmatched_users = 0, set(), set()
        last_id = 0
        while True:
            cr.execute(f"""
                SELECT id, agent_id, company_id FROM {table}
                 WHERE cc_agent_id IS NULL AND agent_id IS NOT NULL AND id > %s
                 ORDER BY id LIMIT %s
            """, (last_id, BATCH))
            rows = cr.fetchall()
            if not rows:
                break
            last_id = rows[-1][0]
            for rec_id, user_id, company_id in rows:
                cr.execute("""
                    SELECT id FROM call_center_agent
                     WHERE user_id = %s AND active AND (company_id IS NULL OR company_id = %s OR %s IS NULL)
                     ORDER BY id
                """, (user_id, company_id, company_id))
                agents = [r[0] for r in cr.fetchall()]
                if not agents:
                    unmatched_users.add(user_id)
                    continue
                if len(agents) > 1:
                    ambiguous_users.add(user_id)
                cr.execute(f"UPDATE {table} SET cc_agent_id = %s WHERE id = %s", (agents[0], rec_id))
                matched += 1
            cr.commit()
        for user_id in sorted(ambiguous_users):
            _logger.warning('restaurant_call_center 20.0.1.2.0: user %s has several employees; the lowest id was used '
                            'on %s', user_id, table)
        _logger.info('restaurant_call_center 20.0.1.2.0: %s: %d row(s) matched to an employee, %d user(s) without '
                     'employee (rows left empty): %s', table, matched, len(unmatched_users), sorted(unmatched_users))


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    _recover_internal_notes(env)
    _backfill_employees(env)
