# -*- coding: utf-8 -*-
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    etransfer_email = fields.Char(
        string='e-Transfer Payment Email',
        help='Shown on IT Support invoices under Payment Methods as the address customers '
             'should send Interac e-Transfer payments to.',
    )
    show_client_downloads = fields.Boolean(
        string='Show Client Downloads',
        default=True,
        help='When off, the public /download pages, the staff download pages and the '
             'download link on the portal pairing page are hidden (404). Turn off for '
             'companies that do not use the desktop client yet, e.g. TabOnline.',
    )
