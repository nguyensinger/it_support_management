# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    it_support_commission_rate = fields.Float(
        string='IT Support Commission Rate (%)', default=60.0,
        help='Percentage of the billed session revenue this agent earns as commission. '
             'Snapshotted onto each monthly payroll record when it is generated, so '
             'changing this later does not retroactively affect past payroll.',
    )
    is_it_support_staff = fields.Boolean(
        compute='_compute_is_it_support_staff', store=True,
        string='Is IT Support Staff',
    )

    @api.depends('group_ids')
    def _compute_is_it_support_staff(self):
        # raise_if_not_found=False: during a fresh install this stored field is
        # first computed before the security data (the groups) is loaded.
        staff_groups = self.env['res.groups']
        for xmlid in ('it_support_management.group_it_support_agent',
                      'it_support_management.group_it_support_manager'):
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                staff_groups |= group
        for user in self:
            user.is_it_support_staff = bool(user.group_ids & staff_groups)
