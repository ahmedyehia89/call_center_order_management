# Restaurant Call Center Order Management (Odoo 20)

Install: copy `restaurant_call_center` into your addons path, update the apps list, install.
Requires: base, mail, contacts, point_of_sale, pos_restaurant, hr, account, stock, base_geolocalize.

## Setup
1. *Call Center > Configuration > Branches*: create branches (warehouse for stock, address, hours, zones, staff/managers, branch menu & prices).
2. *Configuration > POS Registers*: tick the register(s) that receive call-center orders, choose the branch and channel.
3. Create the console employees (*Configuration > Employees*), set each code with *Set Code* (4-8 digits). All employees may share one Odoo login; each opens his own session on the console lock screen.
4. Assign users to the groups *Agent*, *Branch User*, *Branch Manager*, *Call Center Manager* (user form > Restaurant Call Center).
5. Configure the PBX to call the webhook: see `docs/WEBHOOK.md`.

## Security (Odoo 20)
Odoo 20 replaces `ir.model.access.csv` and `ir.rule` by a single `ir.access` model, so this module ships
`security/ir.access.csv`: group permissions (union), branch-level domains for Branch Users/Managers and
company restrictions.

## Notes
* Orders without an open POS session are queued and pushed when a session opens (and by a 2-minute scheduled action).
* Scheduled orders are pushed `schedule_lead_minutes` before their due time.
* Cancelling needs the *Call Center Manager* group, or the *Branch Manager* group on the order's branch, and always goes through the reason wizard; cancelling the draft POS order cancels the call-center order and vice versa.

## Tests
`odoo-bin -d DB -u restaurant_call_center --test-enable --test-tags /restaurant_call_center --stop-after-init`

## System parameters (`call_center.*`)
`schedule_lead_minutes` (60), `routing_tiebreak` (distance|load|hours), `sla_hours_<severity>` (positive),
`missed_call_minutes` (5), `stale_call_hours` (12), `agent_session_idle_hours` (8),
`webhook_dedupe_seconds` (120), `webhook_rate_limit_per_minute` (60).
