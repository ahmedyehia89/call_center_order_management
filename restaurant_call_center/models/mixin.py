# -*- coding: utf-8 -*-
import logging

from odoo import _, api, models
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)

GROUP_AGENT = 'restaurant_call_center.group_call_center_agent'
GROUP_BRANCH_USER = 'restaurant_call_center.group_call_center_branch_user'
GROUP_BRANCH_MANAGER = 'restaurant_call_center.group_call_center_branch_manager'
GROUP_MANAGER = 'restaurant_call_center.group_call_center_manager'
ALL_GROUPS = (GROUP_AGENT, GROUP_BRANCH_USER, GROUP_BRANCH_MANAGER, GROUP_MANAGER)


class CallCenterBusMixin(models.AbstractModel):
    _name = 'call.center.bus.mixin'
    _description = 'Call Center Helpers (bus, groups)'

    @api.model
    def _cc_user_in_group(self, user, xmlid):
        return bool(user.has_group(xmlid))

    @api.model
    def _cc_target_users(self, group_xmlids=None):
        group_xmlids = group_xmlids or ALL_GROUPS
        users = self.env['res.users'].sudo().search([('share', '=', False)])
        return users.filtered(lambda u: any(self._cc_user_in_group(u, g) for g in group_xmlids))

    @api.model
    def _cc_bus_send(self, notif_type, payload, users=None):
        """Send a notification to the given users (default: every call-center user).

        Odoo 20 delivers user-targeted notifications to the browser listening for ``notif_type``
        (``bus_service.subscribe(notif_type, cb)``); sending to partners is deprecated.
        """
        users = users if users is not None else self._cc_target_users()
        failed = []
        for user in users:
            try:
                user.sudo()._bus_send(notif_type, payload)
            except Exception as exc:  # noqa: BLE001 - reported below, never silent
                failed.append('%s (%s)' % (user.login, exc))
        if failed:
            _logger.warning('Call center notification "%s" could not be delivered to %d user(s): %s',
                            notif_type, len(failed), '; '.join(failed))
        return not failed

    @api.model
    def _console_check(self):
        user = self.env.user
        if not (self._cc_user_in_group(user, GROUP_AGENT) or self._cc_user_in_group(user, GROUP_MANAGER)):
            raise AccessError(_('Only Call Center agents can use the console.'))

    @api.model
    def _console_session(self, token, touch=True):
        """Validate the console token and return the open agent session (sudo record)."""
        self._console_check()
        return self.env['call.center.agent.session']._validate_token(token, touch=touch)
