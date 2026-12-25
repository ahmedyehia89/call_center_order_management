# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


class CallCenterAgentCodeWizard(models.TransientModel):
    _name = 'call.center.agent.code.wizard'
    _description = 'Set Employee Code'

    agent_id = fields.Many2one('call.center.agent', string='Employee', required=True, readonly=True)
    code = fields.Char(string='New Code', help='4 to 8 digits.')
    code_confirm = fields.Char(string='Confirm Code')

    def action_confirm(self):
        self.ensure_one()
        if self.code != self.code_confirm:
            raise UserError(_('The two codes do not match.'))
        self.agent_id.set_code(self.code)
        # do not leave the clear code in the transient table
        self.sudo().write({'code': False, 'code_confirm': False})
        return {'type': 'ir.actions.act_window_close'}
