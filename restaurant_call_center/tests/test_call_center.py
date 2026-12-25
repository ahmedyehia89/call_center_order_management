# -*- coding: utf-8 -*-
import json
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import HttpCase, TransactionCase


@tagged('post_install', '-at_install', 'call_center')
class TestCallCenter(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.Branch = env['call.center.branch']
        cls.Order = env['call.center.order']
        cls.near = cls.Branch.create({'name': 'Near', 'latitude': 30.05, 'longitude': 31.33,
                                      'open_from': 0, 'open_to': 0, 'delivery_radius_km': 10})
        cls.far = cls.Branch.create({'name': 'Far', 'latitude': 30.10, 'longitude': 31.40,
                                     'open_from': 0, 'open_to': 0, 'delivery_radius_km': 20})
        cls.product = env['product.product'].create({
            'name': 'Test Burger', 'list_price': 100.0, 'available_in_pos': True, 'sale_ok': True})
        cls.partner = env['res.partner'].create({'name': 'Test Customer', 'phone': '01011112222'})
        cls.config = env['pos.config'].create({'name': 'CC Register Test'})
        cls.config.write({'is_call_center_register': True, 'call_center_branch_id': cls.near.id})

    def _order(self, **kw):
        vals = {'partner_id': self.partner.id, 'branch_id': self.near.id, 'order_type': 'pickup',
                'line_ids': [(0, 0, {'product_id': self.product.id, 'qty': 2})]}
        vals.update(kw)
        return self.Order.create(vals)

    def _open_session(self):
        session = self.env['pos.session'].create({'config_id': self.config.id})
        session.write({'state': 'opened'})
        return session

    # ---------------- routing ----------------
    def test_zone_match(self):
        self.env['call.center.zone'].create({'name': 'Z', 'branch_id': self.far.id, 'radius_km': 2,
                                             'center_latitude': 31.0, 'center_longitude': 32.0})
        # point close to "near" (radius default applies, no zone) and outside the zone of "far"
        branch, reason, _dist = self.Branch.route_for_coordinates(30.051, 31.331)
        self.assertEqual(branch, self.near)
        self.assertIn('zone', reason.lower())

    def test_tiebreak_distance_and_load(self):
        branch, _r, _d = self.Branch.route_for_coordinates(30.06, 31.34)
        self.assertEqual(branch, self.near, 'the nearest covering branch wins by default')
        self.env['ir.config_parameter'].sudo().set_str('call_center.routing_tiebreak', 'load')
        for _i in range(3):
            self._order().action_confirm()
        branch, _r, _d = self.Branch.route_for_coordinates(30.06, 31.34)
        self.assertEqual(branch, self.far, 'with the load rule the less busy branch wins')

    def test_override_reason_is_mandatory(self):
        with self.assertRaises(ValidationError):
            self._order(suggested_branch_id=self.far.id)
        order = self._order(suggested_branch_id=self.far.id, override_reason='customer asked')
        self.assertTrue(order.branch_override)

    # ---------------- queue ----------------
    def test_queue_then_flush_on_session_open(self):
        order = self._order()
        order.action_confirm()
        self.assertEqual((order.push_state, order.queue_reason), ('queued', 'no_session'))
        self._open_session()
        self.assertEqual(order.push_state, 'pushed')
        self.assertTrue(order.pos_order_id)
        self.assertFalse(json.loads(order.pos_order_id.internal_note or '[]'), 'internal_note stays valid JSON')

    def test_queued_order_in_preparing_state_is_flushed(self):
        order = self._order()
        order.action_confirm()
        order.with_context(cc_internal=True).write({'state': 'preparing'})
        session = self.env['pos.session'].create({'config_id': self.config.id})
        session.write({'state': 'opened'})
        self.assertTrue(order.pos_order_id)

    def test_scheduled_order_waits_for_its_time(self):
        due = fields.Datetime.now() + timedelta(minutes=90)
        order = self._order(is_scheduled=True, scheduled_datetime=due)
        self._open_session()
        order.action_confirm()
        self.assertEqual((order.push_state, order.queue_reason), ('queued', 'scheduled'))
        order.scheduled_datetime = fields.Datetime.now() + timedelta(minutes=30)
        self.Order._cron_push_queued()
        self.assertEqual(order.push_state, 'pushed')
        self.assertIn('DUE', order.pos_order_id.floating_order_name)

    # ---------------- cancellation ----------------
    def test_cancel_from_call_center_cancels_pos_order(self):
        self._open_session()
        order = self._order()
        order.action_confirm()
        reason = self.env.ref('restaurant_call_center.cancel_reason_duplicate')
        order._do_cancel(reason, 'duplicate call')
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(order.pos_order_id.state, 'cancel')

    def test_cancel_from_pos_cancels_call_center_order(self):
        self._open_session()
        order = self._order()
        order.action_confirm()
        order.pos_order_id.write({'state': 'cancel'})
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(order.cancelled_from, 'pos')

    def test_agent_cannot_cancel(self):
        agent = self.env['res.users'].create({
            'name': 'Agent', 'login': 'agent_cancel_test',
            'group_ids': [(6, 0, [self.env.ref('restaurant_call_center.group_call_center_agent').id])]})
        order = self._order()
        order.action_confirm()
        with self.assertRaises(AccessError):
            order.with_user(agent).action_cancel()

    def test_deleting_pos_order_marks_the_order_failed_and_it_can_be_sent_again(self):
        self._open_session()
        order = self._order()
        order.action_confirm()
        pos_order = order.pos_order_id
        pos_name = pos_order.display_name
        pos_order.unlink()
        self.assertEqual(order.state, 'taken', 'the call-center order is not cancelled')
        self.assertEqual(order.push_state, 'failed')
        self.assertFalse(order.pos_order_id)
        self.assertIn(pos_name, order.push_error)
        self.assertTrue(any(order.push_error in (m.body or '') or 'deleted' in (m.body or '') for m in order.message_ids))
        order.action_retry_push()
        self.assertEqual(order.push_state, 'pushed')
        self.assertTrue(order.pos_order_id)

    def test_deleting_pos_order_of_a_cancelled_order_changes_nothing(self):
        self._open_session()
        order = self._order()
        order.action_confirm()
        order._do_cancel(self.env.ref('restaurant_call_center.cancel_reason_duplicate'), 'dup')
        order.pos_order_id.unlink()
        self.assertEqual((order.state, order.push_state), ('cancelled', 'pushed'))

    # ---------------- totals / payment ----------------
    def test_total_includes_tax_like_the_pos(self):
        tax = self.env['account.tax'].create({'name': 'VAT 14 test', 'amount': 14.0, 'amount_type': 'percent',
                                              'type_tax_use': 'sale', 'company_id': self.env.company.id})
        self.product.taxes_id = tax
        self._open_session()
        order = self._order()
        order.action_confirm()
        self.assertAlmostEqual(order.amount_total, 228.0)
        self.assertAlmostEqual(order.amount_tax, 28.0)
        self.assertAlmostEqual(order.pos_order_id.amount_total, order.amount_total)

    def test_payment_method_must_belong_to_the_branch(self):
        foreign = self.env['pos.payment.method'].create({'name': 'Foreign', 'type': 'cash', 'company_id': self.env.company.id})
        with self.assertRaises(ValidationError):
            self._order(expected_payment_method_id=foreign.id)
        method = self.config.payment_method_ids[:1]
        order = self._order(expected_payment_method_id=method.id)
        self.assertEqual(order.expected_payment_method_id, method)

    # ---------------- employees ----------------
    def test_employee_sessions_and_lockout(self):
        user = self.env.user
        group = self.env.ref('restaurant_call_center.group_call_center_manager')
        user.write({'group_ids': [(4, group.id)]})
        a = self.env['call.center.agent'].create({'name': 'Mona', 'user_id': user.id})
        b = self.env['call.center.agent'].create({'name': 'Omar', 'user_id': user.id})
        a.set_code('1234')
        b.set_code('5678')
        Session = self.env['call.center.agent.session']
        for _i in range(5):
            res = Session.console_unlock(a.id, '0000')
            self.assertFalse(res['ok'])
        self.assertFalse(Session.console_unlock(a.id, '1234')['ok'], 'Mona is locked')
        ok = Session.console_unlock(b.id, '5678')
        self.assertTrue(ok['ok'], 'Omar is not affected')
        order = self.Order.console_create_order(ok['token'], {
            'partner_id': self.partner.id, 'branch_id': self.near.id, 'order_type': 'pickup',
            'cc_agent_id': a.id, 'lines': [{'product_id': self.product.id, 'qty': 1}]})
        self.assertEqual(self.Order.browse(order['id']).cc_agent_id, b, 'the employee comes from the token')
        with self.assertRaises(AccessError):
            self.Order.console_search('bad-token', 'test')

    # ---------------- agent-only user (bug C, D4) ----------------
    def _agent_user(self, login='agent_only_test'):
        return self.env['res.users'].create({
            'name': login, 'login': login,
            'group_ids': [(6, 0, [self.env.ref('restaurant_call_center.group_call_center_agent').id])]})

    def test_agent_only_user_can_choose_payment_method_and_create_customer(self):
        user = self._agent_user()
        method = self.config.payment_method_ids[:1]
        order = self._order().with_user(user)
        order.write({'expected_payment_method_id': method.id})
        self.assertEqual(order.expected_payment_method_id.name, method.name)
        self.assertIn(method, order.available_payment_method_ids)
        agent = self.env['call.center.agent'].create({'name': 'Sara', 'user_id': user.id})
        agent.set_code('4321')
        token = self.env['call.center.agent.session'].with_user(user).console_unlock(agent.id, '4321')['token']
        res = self.Order.with_user(user).console_save_customer(token, {'name': 'New One', 'phone': '+20 100 777 8888'})
        self.assertEqual(res['phone'], '201007778888', 'phone is normalised to digits')

    def test_reload_requires_a_new_session(self):
        user = self._agent_user('agent_reload_test')
        agent = self.env['call.center.agent'].create({'name': 'Hana', 'user_id': user.id})
        agent.set_code('1111')
        Session = self.env['call.center.agent.session'].with_user(user)
        token = Session.console_unlock(agent.id, '1111')['token']
        Session.console_end_session(token)
        with self.assertRaises(AccessError):
            self.Order.with_user(user).console_bootstrap(token)

    # ---------------- complaints / SLA (D9, D29) ----------------
    def test_close_without_resolution_is_not_met(self):
        complaint_type = self.env.ref('restaurant_call_center.complaint_type_cold_bad_food')
        complaint = self.env['call.center.complaint'].create({
            'subject': 'Cold', 'partner_id': self.partner.id, 'type_id': complaint_type.id})
        complaint.action_close()
        self.assertTrue(complaint.closed_without_resolution)
        self.assertFalse(complaint.date_resolved)
        self.assertEqual(complaint.sla_state, 'unresolved')

    def test_sla_parameter_zero_is_refused(self):
        with self.assertRaises(ValidationError):
            self.env['ir.config_parameter'].sudo().set_float('call_center.sla_hours_high', 0.0)

    # ---------------- calls (D27) ----------------
    def test_stale_calls_are_closed(self):
        old = fields.Datetime.now() - timedelta(hours=30)
        call = self.env['call.center.call'].create({'phone': '1', 'state': 'in_progress', 'start_datetime': old})
        self.env['call.center.call']._cron_sweep_calls()
        self.assertEqual((call.state, call.outcome), ('auto_closed', 'abandoned'))

    # ---------------- geolocation (D17) ----------------
    def test_edited_address_is_geolocated_again(self):
        partner = self.env['res.partner'].create({'name': 'Geo', 'street': 'Old street', 'city': 'Cairo'})
        with patch.object(type(partner), '_geo_localize', return_value=(30.0, 31.0)):
            partner._cc_geolocate()
        self.assertEqual(partner.partner_latitude, 30.0)
        partner.street = 'New street'
        with patch.object(type(partner), '_geo_localize', return_value=(29.0, 30.0)):
            partner._cc_geolocate()
        self.assertEqual(partner.partner_latitude, 29.0)
        partner.street = 'Unknown street'
        with patch.object(type(partner), '_geo_localize', return_value=None):
            partner._cc_geolocate()
        self.assertFalse(partner.partner_latitude, 'coordinates are cleared when no match is found')

    # ---------------- menu (D16, D20, D21) ----------------
    def test_menu_is_paginated_and_empty_menu_sells_everything(self):
        menu = self.near.get_menu(limit=1)
        self.assertEqual(len(menu['items']), 1)
        self.assertIsNotNone(menu['next_offset'], 'a cut menu is flagged, never truncated silently')
        self.assertFalse(self.near._availability(self.product).get(self.product.id))

    # ---------------- unlock throttle (item 7) ----------------
    def test_unlock_throttle_is_per_acting_user(self):
        group = self.env.ref('restaurant_call_center.group_call_center_agent')
        u1 = self.env['res.users'].create({'name': 'U1', 'login': 'thr_u1', 'group_ids': [(6, 0, [group.id])]})
        u2 = self.env['res.users'].create({'name': 'U2', 'login': 'thr_u2', 'group_ids': [(6, 0, [group.id])]})
        Agent = self.env['call.center.agent']
        agents = [Agent.create({'name': 'A%s' % i, 'user_id': u1.id}) for i in range(4)]
        for a in agents:
            a.set_code('1234')
        shared = Agent.create({'name': 'Shared', 'user_id': u2.id})
        shared.set_code('1234')
        Session1 = self.env['call.center.agent.session'].with_user(u1)
        for i in range(15):
            self.assertFalse(Session1.console_unlock(agents[i % 3].id, '0000')['ok'])
        res = Session1.console_unlock(agents[3].id, '1234')
        self.assertFalse(res['ok'], 'throttled: even the right code is refused')
        self.assertIn('Invalid employee or code', res['message'])
        self.assertTrue(self.env['call.center.agent.session'].with_user(u2).console_unlock(shared.id, '1234')['ok'],
                        'another user is not affected')
        key = Session1._throttle_key()
        param = self.env['ir.config_parameter'].sudo()
        state = json.loads(param.get_str(key))
        state['blocked_until'] = 1.0
        state['fails'] = []
        param.set_str(key, json.dumps(state))
        self.assertTrue(Session1.console_unlock(agents[3].id, '1234')['ok'], 'after the block the user can sign in')

    def test_manager_unlock_works_during_the_block(self):
        user = self._agent_user('thr_user3')
        agent = self.env['call.center.agent'].create({'name': 'Locked', 'user_id': user.id})
        agent.set_code('1234')
        for _i in range(5):
            self.env['call.center.agent.session'].with_user(user).console_unlock(agent.id, '0000')
        self.assertTrue(agent.sudo().locked_until)
        agent.action_unlock()
        self.assertFalse(agent.sudo().locked_until)

    def test_delivery_fee_zone_line_and_remove(self):
        zone = self.env['call.center.zone'].create({
            'name': 'Fee Zone', 'branch_id': self.near.id, 'radius_km': 10,
            'center_latitude': 30.05, 'center_longitude': 31.33, 'delivery_fee': 25.0,
        })
        order = self._order(order_type='delivery', delivery_fee=25.0)
        order._sync_delivery_fee_line()
        fee_lines = order.line_ids.filtered('is_delivery_fee')
        self.assertEqual(len(fee_lines), 1)
        self.assertEqual(fee_lines.price_unit, 25.0)
        order.write({'delivery_fee': 40.0})
        self.assertEqual(len(order.line_ids.filtered('is_delivery_fee')), 1)
        self.assertEqual(order.delivery_fee_line_id.price_unit, 40.0)
        order.write({'delivery_fee': 0.0})
        self.assertFalse(order.line_ids.filtered('is_delivery_fee'))

    def test_complaint_type_other_description_and_default(self):
        other = self.env.ref('restaurant_call_center.complaint_type_other')
        with self.assertRaises(ValidationError):
            self.env['call.center.complaint'].create({
                'subject': 'Other', 'partner_id': self.partner.id,
                'type_id': other.id, 'description': '',
            })
        late = self.env.ref('restaurant_call_center.complaint_type_late_delivery')
        complaint = self.env['call.center.complaint'].create({
            'subject': 'Late', 'partner_id': self.partner.id, 'type_id': late.id,
        })
        self.assertEqual(complaint.severity, 'high')


@tagged('post_install', '-at_install', 'call_center')
class TestCallCenterWebhook(HttpCase):

    def setUp(self):
        super().setUp()
        self.params = self.env['ir.config_parameter'].sudo()
        self.params.set_str('call_center.webhook_token', 'tok')
        self.params.set_int('call_center.webhook_rate_limit_per_minute', 3)
        self.params.set_int('call_center.webhook_rate_limit_global_per_minute', 600)
        self.params.set_int('call_center.webhook_rejected_total', 0)

    def _post(self, **body):
        return self.url_open('/call_center/webhook/incoming_call', data=json.dumps(body),
                             headers={'X-Webhook-Token': 'tok', 'Content-Type': 'application/json'})

    def test_limit_is_per_key_and_rejections_are_counted(self):
        codes = {}
        for agent in ('agentA', 'agentB'):
            codes[agent] = [self._post(phone='0100000000%d' % i, call_id='%s-%d' % (agent, i),
                                       agent_login=agent).status_code for i in range(4)]
        self.assertEqual(codes['agentA'].count(429), 1)
        self.assertEqual(codes['agentB'].count(429), 1)
        self.assertEqual(self.params.get_int('call_center.webhook_rejected_total'), 2)
        self.assertTrue(self.params.get_str('call_center.webhook_rejected_last'))

    def test_duplicate_does_not_consume_quota(self):
        for _i in range(5):
            res = self._post(phone='01000000009', call_id='same', agent_login='agentC')
            self.assertEqual(res.status_code, 200)
        self.assertEqual(self.params.get_int('call_center.webhook_rejected_total'), 0)
        self.assertTrue(res.json().get('duplicate'))

    def test_global_ceiling(self):
        self.params.set_int('call_center.webhook_rate_limit_global_per_minute', 2)
        statuses = [self._post(phone='0100000001%d' % i, call_id='g%d' % i, agent_login='k%d' % i).status_code
                    for i in range(3)]
        self.assertEqual(statuses, [200, 200, 429])
