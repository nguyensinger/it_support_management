# -*- coding: utf-8 -*-
"""School server health reports + per-school status dashboard.

Each school sends a structured health report daily (07:00 school time) and
on demand, through it.support.discuss.bridge.bridge_health_report. Reports
are kept as history; it.support.school.status holds the latest snapshot per
school for the dashboard, warning schools first.
"""
from datetime import timedelta

from odoo import api, fields, models

# A school reports daily; older than this means the report pipeline itself
# may be down, which is a warning sign worth surfacing.
STALE_AFTER_HOURS = 30

STATUS_PRIORITY = {'warning': 0, 'stale': 1, 'no_report': 2, 'ok': 3}


class ItSupportHealthReport(models.Model):
    _name = 'it.support.health.report'
    _description = 'School Server Health Report'
    _order = 'reported_at desc, id desc'

    customer_id = fields.Many2one(
        'res.partner', string='Customer', required=True, index=True,
        domain="[('is_company', '=', True)]", ondelete='cascade',
    )
    reported_at = fields.Datetime(string='Reported At', required=True)
    received_at = fields.Datetime(
        string='Received At', required=True, default=fields.Datetime.now)
    status = fields.Selection(
        [('ok', 'OK'), ('warning', 'Warning')],
        string='Status', required=True, default='ok',
    )
    load1 = fields.Float(string='Load 1m')
    load5 = fields.Float(string='Load 5m')
    cpus = fields.Integer(string='CPUs')
    mem_available_mb = fields.Integer(string='Memory Available (MB)')
    mem_total_mb = fields.Integer(string='Memory Total (MB)')
    disk_used_pct = fields.Float(string='Disk Used (%)')
    disk_free_gb = fields.Float(string='Disk Free (GB)')
    backup_name = fields.Char(string='Latest Backup')
    backup_size_mb = fields.Float(string='Backup Size (MB)')
    backup_at = fields.Datetime(string='Backup At')
    backup_age_hours = fields.Float(string='Backup Age (hours)')
    ssh_failed = fields.Integer(string='SSH Failed Logins')
    new_users_24h = fields.Integer(string='New Users (24h)')
    warnings = fields.Text(string='Warnings')
    warning_count = fields.Integer(
        string='Warning Count', compute='_compute_warning_count')

    @api.depends('warnings')
    def _compute_warning_count(self):
        for rec in self:
            rec.warning_count = len([
                line for line in (rec.warnings or '').splitlines() if line.strip()
            ])


class ItSupportSchoolStatus(models.Model):
    _name = 'it.support.school.status'
    _description = 'School Health Dashboard (latest snapshot per school)'
    _order = 'sort_priority, customer_id'

    customer_id = fields.Many2one(
        'res.partner', string='School', required=True, ondelete='cascade',
        domain="[('is_company', '=', True)]",
    )
    last_report_id = fields.Many2one(
        'it.support.health.report', string='Latest Report', ondelete='set null')
    status = fields.Selection(
        [('warning', 'Warning'), ('stale', 'No Recent Report'),
         ('no_report', 'No Report Yet'), ('ok', 'OK')],
        string='Health Status', required=True, default='no_report',
    )
    sort_priority = fields.Integer(default=STATUS_PRIORITY['no_report'])

    reported_at = fields.Datetime(related='last_report_id.reported_at', string='Reported At')
    received_at = fields.Datetime(related='last_report_id.received_at', string='Received At')
    load1 = fields.Float(related='last_report_id.load1', string='Load 1m')
    load5 = fields.Float(related='last_report_id.load5', string='Load 5m')
    cpus = fields.Integer(related='last_report_id.cpus', string='CPUs')
    mem_available_mb = fields.Integer(
        related='last_report_id.mem_available_mb', string='Memory Available (MB)')
    mem_total_mb = fields.Integer(
        related='last_report_id.mem_total_mb', string='Memory Total (MB)')
    disk_used_pct = fields.Float(
        related='last_report_id.disk_used_pct', string='Disk Used (%)')
    disk_free_gb = fields.Float(
        related='last_report_id.disk_free_gb', string='Disk Free (GB)')
    backup_name = fields.Char(related='last_report_id.backup_name', string='Latest Backup')
    backup_size_mb = fields.Float(
        related='last_report_id.backup_size_mb', string='Backup Size (MB)')
    backup_at = fields.Datetime(related='last_report_id.backup_at', string='Backup At')
    backup_age_hours = fields.Float(
        related='last_report_id.backup_age_hours', string='Backup Age (hours)')
    ssh_failed = fields.Integer(
        related='last_report_id.ssh_failed', string='SSH Failed Logins')
    new_users_24h = fields.Integer(
        related='last_report_id.new_users_24h', string='New Users (24h)')
    warnings = fields.Text(related='last_report_id.warnings', string='Warnings')

    report_ids = fields.One2many(
        'it.support.health.report', 'customer_id', string='Health Reports')

    ticket_total = fields.Integer(string='Tickets Received', compute='_compute_ticket_counts')
    ticket_open = fields.Integer(string='Tickets Open', compute='_compute_ticket_counts')
    ticket_done = fields.Integer(string='Tickets Done', compute='_compute_ticket_counts')
    ticket_overdue = fields.Integer(string='Tickets Overdue', compute='_compute_ticket_counts')

    _sql_constraints = [
        ('customer_unique', 'unique(customer_id)',
         'Each school can have only one dashboard row.'),
    ]

    def _compute_ticket_counts(self):
        Ticket = self.env['it.support.ticket'].sudo()
        now = fields.Datetime.now()
        for rec in self:
            base = [('customer_id', '=', rec.customer_id.id)]
            rec.ticket_total = Ticket.search_count(base)
            rec.ticket_open = Ticket.search_count(
                base + [('state', 'in', ('new', 'assigned', 'in_progress', 'paused'))])
            rec.ticket_done = Ticket.search_count(base + [('state', '=', 'done')])
            rec.ticket_overdue = Ticket.search_count(
                base + [('state', 'in', ('new', 'assigned', 'in_progress', 'paused')),
                        ('sla_resolution_deadline', '!=', False),
                        ('sla_resolution_deadline', '<', now)])

    @api.model
    def _upsert_from_report(self, report):
        status_row = self.sudo().search(
            [('customer_id', '=', report.customer_id.id)], limit=1)
        vals = {
            'last_report_id': report.id,
            'status': report.status,
            'sort_priority': STATUS_PRIORITY[report.status],
        }
        if status_row:
            status_row.write(vals)
        else:
            status_row = self.sudo().create(
                dict(vals, customer_id=report.customer_id.id))
        return status_row

    def action_view_health_trends(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Health Trends — %s' % self.customer_id.name,
            'res_model': 'it.support.health.report',
            'view_mode': 'graph,pivot,list',
            'domain': [('customer_id', '=', self.customer_id.id)],
            'context': {'graph_measure': 'disk_used_pct'},
        }

    def action_view_tickets(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Tickets — %s' % self.customer_id.name,
            'res_model': 'it.support.ticket',
            'view_mode': 'graph,pivot,list,form',
            'domain': [('customer_id', '=', self.customer_id.id)],
        }

    @api.model
    def _cron_refresh_status(self):
        """Hourly: ensure a dashboard row per linked school and flag schools
        whose daily report has stopped arriving."""
        Link = self.env['it.support.channel.link'].sudo()
        for link in Link.search([]):
            if not self.sudo().search(
                    [('customer_id', '=', link.customer_id.id)], limit=1):
                self.sudo().create({'customer_id': link.customer_id.id})
        threshold = fields.Datetime.now() - timedelta(hours=STALE_AFTER_HOURS)
        stale_rows = self.sudo().search([
            ('status', 'in', ('ok', 'warning')),
            ('last_report_id.received_at', '<', threshold),
        ])
        stale_rows.write({
            'status': 'stale',
            'sort_priority': STATUS_PRIORITY['stale'],
        })
