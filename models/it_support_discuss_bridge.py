# -*- coding: utf-8 -*-
"""Discuss bridge: one shared Discuss channel per school/customer, synced
two ways between the school's Odoo and TabOnline.

The school system sits on an internal network TabOnline cannot reach, so the
school drives both directions over XML-RPC with the API account:
  * bridge_connect        - first connection, creates/finds the channel
  * bridge_post_message   - school pushes a message from its channel
  * bridge_fetch_messages - school polls for TabOnline replies
Tickets created for a linked customer are also posted into the channel
automatically (see it_support_ticket.create).

Loop/duplication safety: every synced message is recorded in
it.support.synced.message with its origin. Fetch never returns
school-originated messages, and post is idempotent on origin_ref.
"""
import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB per file


class ItSupportChannelLink(models.Model):
    _name = 'it.support.channel.link'
    _description = 'IT Support Discuss Channel Link (per customer/school)'

    customer_id = fields.Many2one(
        'res.partner', string='Customer', required=True, ondelete='cascade',
        domain="[('is_company', '=', True)]",
    )
    channel_id = fields.Many2one(
        'discuss.channel', string='Discuss Channel', required=True, ondelete='cascade',
    )
    api_user_id = fields.Many2one(
        'res.users', string='API User',
        help='Reserved for per-school API accounts: when set, bridge calls for '
             'this customer must come from this user.',
    )
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ('customer_unique', 'unique(customer_id)',
         'Each customer can have only one Discuss channel link.'),
    ]


class ItSupportSyncedMessage(models.Model):
    _name = 'it.support.synced.message'
    _description = 'IT Support Synced Discuss Message (dedupe ledger)'

    link_id = fields.Many2one(
        'it.support.channel.link', string='Channel Link', required=True, ondelete='cascade',
    )
    origin = fields.Selection(
        [('school', 'School'), ('tabonline', 'TabOnline')],
        string='Origin', required=True,
    )
    origin_ref = fields.Char(string='Origin Reference', required=True)
    message_id = fields.Many2one('mail.message', string='Channel Message', ondelete='set null')

    _sql_constraints = [
        ('origin_unique', 'unique(link_id, origin, origin_ref)',
         'This message has already been synced.'),
    ]


class ItSupportDiscussBridge(models.AbstractModel):
    _name = 'it.support.discuss.bridge'
    _description = 'IT Support Discuss Bridge API (school <-> TabOnline)'

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    @api.model
    def _staff_partners(self):
        agent_group = self.env.ref(
            'it_support_management.group_it_support_agent', raise_if_not_found=False)
        manager_group = self.env.ref(
            'it_support_management.group_it_support_manager', raise_if_not_found=False)
        group_ids = [g.id for g in (agent_group, manager_group) if g]
        users = self.env['res.users'].sudo().search([
            ('group_ids', 'in', group_ids),
            ('active', '=', True),
            ('share', '=', False),
        ])
        return users.mapped('partner_id')

    @api.model
    def _check_customer(self, customer_id, school_name=None):
        customer = self.env['res.partner'].sudo().browse(customer_id)
        if not customer.exists() or not customer.is_company:
            raise UserError(_(
                'Customer ID %s does not exist in TabOnline or is not a company.'
            ) % customer_id)
        if school_name is not None and customer.name != school_name:
            raise UserError(_(
                'Customer ID %s is "%s" in TabOnline, which does not match the '
                'school name "%s". Refusing to bind the channel.'
            ) % (customer_id, customer.name, school_name))
        return customer

    @api.model
    def _check_api_user(self, link):
        if link.api_user_id and self.env.user != link.api_user_id:
            raise UserError(_(
                'This API account is not allowed to sync the channel of %s.'
            ) % link.customer_id.name)

    @api.model
    def _ensure_link(self, customer):
        """Find or create the link + private Discuss channel for a customer,
        and make sure the support team + calling API user are members."""
        Link = self.env['it.support.channel.link'].sudo()
        link = Link.search([('customer_id', '=', customer.id)], limit=1)
        if not link:
            channel = self.env['discuss.channel'].sudo().create({
                'name': customer.name,
                'channel_type': 'group',
            })
            link = Link.create({
                'customer_id': customer.id,
                'channel_id': channel.id,
            })
        self._check_api_user(link)
        # First connection by a per-school API account binds it to this
        # customer, so later calls are isolated to this school.
        if not link.api_user_id and (self.env.user.login or '').endswith('@tabonline.local'):
            link.api_user_id = self.env.user.id
        channel = link.channel_id
        desired = self._staff_partners() | self.env.user.partner_id
        current = channel.channel_member_ids.mapped('partner_id')
        missing = desired - current
        if missing:
            channel.sudo().write({
                'channel_member_ids': [
                    (0, 0, {'partner_id': partner.id}) for partner in missing
                ],
            })
        return link

    @api.model
    def _sender_partner(self, customer, sender_name, sender_email):
        Partner = self.env['res.partner'].sudo()
        partner = Partner.browse()
        if sender_email:
            partner = Partner.search([('email', '=ilike', sender_email)], limit=1)
        if not partner:
            partner = Partner.create({
                'name': sender_name or sender_email or _('School user'),
                'email': sender_email or False,
                'parent_id': customer.id,
                'company_type': 'person',
            })
        return partner

    @api.model
    def _make_attachments(self, channel, attachments):
        ids = []
        for att in attachments or []:
            datas = att.get('datas') or ''
            # base64 length -> approximate decoded size
            if len(datas) * 3 // 4 > MAX_ATTACHMENT_BYTES:
                raise UserError(_(
                    'Attachment "%s" exceeds the 10 MB limit.'
                ) % (att.get('name') or 'file'))
            attachment = self.env['ir.attachment'].sudo().create({
                'name': att.get('name') or 'attachment',
                'datas': datas,
                'res_model': 'discuss.channel',
                'res_id': channel.id,
                'mimetype': att.get('mimetype') or False,
            })
            ids.append(attachment.id)
        return ids

    @api.model
    def _record_synced(self, link, origin, origin_ref, message):
        return self.env['it.support.synced.message'].sudo().create({
            'link_id': link.id,
            'origin': origin,
            'origin_ref': origin_ref,
            'message_id': message.id if message else False,
        })

    # ------------------------------------------------------------------
    # API called by the school system (XML-RPC, API account)
    # ------------------------------------------------------------------
    @api.model
    def bridge_connect(self, customer_id, school_name):
        customer = self._check_customer(customer_id, school_name)
        link = self._ensure_link(customer)
        return {
            'channel_id': link.channel_id.id,
            'channel_name': link.channel_id.name,
            'customer_id': customer.id,
            'customer_name': customer.name,
            # The school names its own channel after the TabOnline company
            # name (Nguyen, 22/12/2026), so return it from the source.
            'company_name': self.env.company.name,
        }

    @api.model
    def bridge_post_message(self, customer_id, origin_ref, sender_name,
                            sender_email, body_html, attachments=None, sent_at=None):
        customer = self._check_customer(customer_id)
        link = self._ensure_link(customer)
        Synced = self.env['it.support.synced.message'].sudo()
        existing = Synced.search([
            ('link_id', '=', link.id),
            ('origin', '=', 'school'),
            ('origin_ref', '=', origin_ref),
        ], limit=1)
        if existing:
            return {
                'tabonline_message_id': existing.message_id.id or False,
                'channel_id': link.channel_id.id,
                'duplicate': True,
            }
        channel = link.channel_id
        author = self._sender_partner(customer, sender_name, sender_email)
        attachment_ids = self._make_attachments(channel, attachments)
        message = channel.sudo().message_post(
            body=Markup(body_html or ''),
            author_id=author.id,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
            attachment_ids=attachment_ids,
        )
        if sent_at:
            message.sudo().write({'date': sent_at})
        self._record_synced(link, 'school', origin_ref, message)
        return {
            'tabonline_message_id': message.id,
            'channel_id': channel.id,
            'duplicate': False,
        }

    @api.model
    def bridge_fetch_messages(self, customer_id, after_message_id=0, limit=50):
        customer = self._check_customer(customer_id)
        link = self.env['it.support.channel.link'].sudo().search(
            [('customer_id', '=', customer.id)], limit=1)
        if not link:
            return {'messages': [], 'latest_message_id': after_message_id or 0}
        self._check_api_user(link)
        channel = link.channel_id
        Message = self.env['mail.message'].sudo()
        domain = [
            ('model', '=', 'discuss.channel'),
            ('res_id', '=', channel.id),
            ('message_type', '=', 'comment'),
        ]
        latest = Message.search(domain, order='id desc', limit=1)
        latest_id = max(latest.id if latest else 0, after_message_id or 0)
        school_synced_ids = self.env['it.support.synced.message'].sudo().search([
            ('link_id', '=', link.id),
            ('origin', '=', 'school'),
        ]).mapped('message_id').ids
        messages = Message.search(
            domain + [('id', '>', after_message_id or 0),
                      ('id', 'not in', school_synced_ids)],
            order='id asc', limit=limit or 50,
        )
        result = []
        for msg in messages:
            result.append({
                'message_id': msg.id,
                'author_name': msg.author_id.name or '',
                'author_email': msg.author_id.email or '',
                'body_html': msg.body or '',
                'date': fields.Datetime.to_string(msg.date) if msg.date else False,
                'attachments': [{
                    'name': att.name,
                    'datas': att.datas.decode() if isinstance(att.datas, bytes) else (att.datas or ''),
                    'mimetype': att.mimetype or '',
                } for att in msg.attachment_ids],
            })
        return {'messages': result, 'latest_message_id': latest_id}

    @api.model
    def bridge_health_report(self, customer_id, metrics):
        """Daily (07:00 school time) / on-demand server health report.
        Only the school's own bound API account may report for it."""
        customer = self._check_customer(customer_id)
        link = self.env['it.support.channel.link'].sudo().search(
            [('customer_id', '=', customer.id)], limit=1)
        if not link:
            raise UserError(_(
                '%s is not connected yet. Call bridge_connect first.'
            ) % customer.name)
        self._check_api_user(link)
        metrics = metrics or {}

        def to_float(key):
            try:
                return float(metrics.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0

        def to_int(key):
            try:
                return int(float(metrics.get(key) or 0))
            except (TypeError, ValueError):
                return 0

        def to_datetime(key):
            value = metrics.get(key)
            if not value:
                return False
            try:
                return fields.Datetime.to_datetime(value)
            except (TypeError, ValueError):
                return False

        warnings = metrics.get('warnings') or []
        if isinstance(warnings, str):
            warnings = [warnings]
        status = metrics.get('status') if metrics.get('status') in ('ok', 'warning') else (
            'warning' if warnings else 'ok')
        report = self.env['it.support.health.report'].sudo().create({
            'customer_id': customer.id,
            'reported_at': to_datetime('reported_at') or fields.Datetime.now(),
            'status': status,
            'load1': to_float('load1'),
            'load5': to_float('load5'),
            'cpus': to_int('cpus'),
            'mem_available_mb': to_int('mem_available_mb'),
            'mem_total_mb': to_int('mem_total_mb'),
            'disk_used_pct': to_float('disk_used_pct'),
            'disk_free_gb': to_float('disk_free_gb'),
            'backup_name': metrics.get('backup_name') or False,
            'backup_size_mb': to_float('backup_size_mb'),
            'backup_at': to_datetime('backup_at'),
            'backup_age_hours': to_float('backup_age_hours'),
            'ssh_failed': to_int('ssh_failed'),
            'new_users_24h': to_int('new_users_24h'),
            'warnings': '\n'.join(str(w) for w in warnings) or False,
        })
        self.env['it.support.school.status']._upsert_from_report(report)
        if status == 'warning':
            self._post_health_warning(link, customer, report)
        return {
            'report_id': report.id,
            'customer_id': customer.id,
            'status': status,
            'received_at': fields.Datetime.to_string(report.received_at),
        }

    @api.model
    def _post_health_warning(self, link, customer, report):
        """Alert the support team in the school's channel. Marked
        origin=school so it is not echoed back to the school."""
        try:
            origin_ref = 'health:%s' % report.id
            Synced = self.env['it.support.synced.message'].sudo()
            if Synced.search([
                ('link_id', '=', link.id), ('origin_ref', '=', origin_ref),
            ], limit=1):
                return
            warning_lines = ''.join(
                '<li>%s</li>' % line
                for line in (report.warnings or '').splitlines() if line.strip())
            body = Markup(
                '<p><strong>⚠️ %s — %s</strong></p><ul>%s</ul>'
            ) % (_('Server health warning'), customer.name, Markup(warning_lines))
            message = link.channel_id.sudo().message_post(
                body=body,
                author_id=self.env.user.partner_id.id,
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
            )
            self._record_synced(link, 'school', origin_ref, message)
        except Exception:
            _logger.exception(
                'Discuss bridge: failed to post health warning for %s',
                customer.name)

    # ------------------------------------------------------------------
    # Ticket auto-post (called from it.support.ticket.create)
    # ------------------------------------------------------------------
    @api.model
    def _is_api_user(self, user, link=None):
        if link and link.api_user_id:
            return user == link.api_user_id
        return bool(user.login) and user.login.endswith('@tabonline.local')

    @api.model
    def post_ticket_to_channel(self, ticket):
        """Post a new ticket into the customer's Discuss channel.
        Never raises: a channel problem must not break ticket creation."""
        try:
            customer = ticket.customer_id
            if not customer:
                return
            link = self.env['it.support.channel.link'].sudo().search(
                [('customer_id', '=', customer.id)], limit=1)
            from_api = self._is_api_user(self.env.user, link)
            if not link:
                if not from_api:
                    return  # internal ticket, no channel yet: stay silent
                link = self._ensure_link(customer)
            origin = 'school' if from_api else 'tabonline'
            origin_ref = 'ticket:%s' % ticket.id
            Synced = self.env['it.support.synced.message'].sudo()
            if Synced.search([
                ('link_id', '=', link.id),
                ('origin_ref', '=', origin_ref),
            ], limit=1):
                return
            channel = link.channel_id
            requester = ticket.end_user_id
            if requester:
                author = self._sender_partner(
                    customer, requester.name, requester.email)
                sender_line = '%s (%s)' % (requester.name, requester.email or '')
            else:
                author = self.env.user.partner_id
                sender_line = self.env.user.name
            body = Markup(
                '<p><strong>🎫 %s — %s</strong></p>'
                '<p>%s: %s</p>%s'
            ) % (
                ticket.name,
                ticket.subject or '',
                _('Requested by'),
                sender_line,
                Markup(ticket.description or ''),
            )
            # Copy ticket attachments (e.g. screenshot) so the originals
            # stay attached to the ticket.
            attachment_ids = []
            ticket_attachments = self.env['ir.attachment'].sudo().search([
                ('res_model', '=', 'it.support.ticket'),
                ('res_id', '=', ticket.id),
            ])
            for att in ticket_attachments:
                copy = self.env['ir.attachment'].sudo().create({
                    'name': att.name,
                    'datas': att.datas,
                    'res_model': 'discuss.channel',
                    'res_id': channel.id,
                    'mimetype': att.mimetype or False,
                })
                attachment_ids.append(copy.id)
            message = channel.sudo().message_post(
                body=body,
                author_id=author.id,
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
                attachment_ids=attachment_ids,
            )
            self._record_synced(link, origin, origin_ref, message)
        except Exception:
            _logger.exception(
                'Discuss bridge: failed to post ticket %s to channel',
                ticket.name if ticket else '?')
