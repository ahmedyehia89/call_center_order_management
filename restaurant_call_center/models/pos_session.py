# -*- coding: utf-8 -*-
from odoo import api, models


class PosSession(models.Model):
    _inherit = 'pos.session'

    @api.model_create_multi
    def create(self, vals_list):
        sessions = super().create(vals_list)
        if sessions.filtered(lambda s: s.state == 'opened'):
            self.env['call.center.order'].sudo()._cron_push_queued()
        return sessions

    def write(self, vals):
        res = super().write(vals)
        if vals.get('state') == 'opened':
            self.env['call.center.order'].sudo()._cron_push_queued()
        return res
