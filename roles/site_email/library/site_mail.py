#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Send one email through an SMTP relay - plain text, and the same report as HTML with its pictures (a
logo) when given. Python standard library only, so it works in every execution environment (no
collection needed)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_mail
short_description: Send an email (plain text, and HTML with its pictures) through an SMTP relay
description:
  - Sends one message with Python's smtplib. Encrypted with STARTTLS (default) or SSL; the relay's
    certificate is checked. A login, when the relay needs one, comes from the environment variables
    SMTP_USERNAME and SMTP_PASSWORD (an AAP "SMTP relay" credential), never from a parameter.
  - In check mode nothing is sent.
options:
  host: {description: The mail relay., type: str, required: true}
  port: {description: Its port., type: int, default: 25}
  security:
    description: starttls (encrypt after connecting), ssl (encrypted from the start), none (not encrypted; a login is then refused).
    type: str
    choices: [starttls, ssl, none]
    default: starttls
  sender: {description: The From address., type: str, required: true}
  to: {description: Recipients., type: list, elements: str, required: true}
  cc: {description: Copy recipients., type: list, elements: str, default: []}
  subject: {description: Subject line., type: str, required: true}
  body: {description: The text (always sent; what a mail client shows when it does not display HTML)., type: str, required: true}
  html: {description: The same report as HTML. When given, the email carries both versions and the client shows the HTML one., type: str}
  images:
    description: "Pictures inside the HTML (a logo): [{cid: name, path: file}] - PNG, JPEG or GIF, attached to the HTML part and
      shown where it says src=\"cid:name\". Ignored without html."
    type: list
    elements: dict
    default: []
  attachments:
    description: "Files attached to the email: [{path: file, filename: the name the reader sees (default - the file's own)}] - a
      workbook (.xlsx), a .csv, a .pdf..."
    type: list
    elements: dict
    default: []
  ca_path: {description: A CA file to trust for the relay's certificate (default - the system's trusted CAs)., type: path}
  timeout: {description: Seconds to wait for the relay., type: int, default: 30}
  probe:
    description: "When true, connect, negotiate TLS, and authenticate (if configured) to verify relay readiness without sending any email."
    type: bool
    default: false
author: site automation
'''

EXAMPLES = r'''
- name: Email the report
  site_mail:
    host: smtp.example.mil
    sender: aap-noreply@example.mil
    to: [ops@example.mil]
    subject: VMware secure boot report
    body: "{{ report_text }}"
'''

RETURN = r'''
recipients: {description: Who the relay accepted., type: list, returned: success}
'''

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from ansible.module_utils.basic import AnsibleModule

IMAGE_TYPES = {'.png': 'png', '.jpg': 'jpeg', '.jpeg': 'jpeg', '.gif': 'gif'}
FILE_TYPES = {'.xlsx': ('application', 'vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
              '.docx': ('application', 'vnd.openxmlformats-officedocument.wordprocessingml.document'), '.csv': ('text', 'csv'),
              '.pdf': ('application', 'pdf'), '.json': ('application', 'json'), '.txt': ('text', 'plain'),
              '.csr': ('text', 'plain'), '.zip': ('application', 'zip')}


def _valid_addr(addr):
    s = str(addr or '').strip()
    if not s or '\r' in s or '\n' in s:
        return False
    _, parsed = parseaddr(s)
    local, sep, domain = parsed.partition('@')
    return bool(sep and local and domain and not any(ch.isspace() for ch in parsed))


def probe_envelope(smtp, sender, recipients):
    """Check that the relay accepts the envelope without sending DATA."""
    sender = parseaddr(sender)[1]
    try:
        code, reply = smtp.mail(sender)
        if code != 250:
            raise smtplib.SMTPSenderRefused(code, reply, sender)
        refused = {}
        for recipient in recipients:
            code, reply = smtp.rcpt(recipient)
            if code not in (250, 251):
                refused[recipient] = (code, reply)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
    finally:
        smtp.rset()


def main():
    module = AnsibleModule(
        argument_spec=dict(
            host=dict(type='str', required=True),
            port=dict(type='int', default=25),
            security=dict(type='str', default='starttls', choices=['starttls', 'ssl', 'none']),
            sender=dict(type='str', required=True),
            to=dict(type='list', elements='str', required=True),
            cc=dict(type='list', elements='str', default=[]),
            subject=dict(type='str', default=''),
            body=dict(type='str', default=''),
            html=dict(type='str'),
            images=dict(type='list', elements='dict', default=[]),
            attachments=dict(type='list', elements='dict', default=[]),
            ca_path=dict(type='path'),
            timeout=dict(type='int', default=30),
            probe=dict(type='bool', default=False),
        ),
        supports_check_mode=True,
    )
    p = module.params
    user = os.environ.get('SMTP_USERNAME') or None
    password = os.environ.get('SMTP_PASSWORD') or ''
    recipients = [r for r in p['to'] + p['cc'] if r]
    where = '%s:%s' % (p['host'], p['port'])
    if not recipients:
        module.fail_json(msg='no recipient')
    if not _valid_addr(p['sender']):
        module.fail_json(msg='invalid sender address: %r' % p['sender'])
    bad_rcpts = [r for r in recipients if not _valid_addr(r)]
    if bad_rcpts:
        module.fail_json(msg='invalid recipient address(es): %s' % ', '.join(bad_rcpts))
    if user and p['security'] == 'none':
        module.fail_json(msg='refused: an SMTP login is attached but report_email_security is none - the password would '
                             'cross the network unencrypted. Use starttls or ssl, or a relay that needs no login.')
    if not p['probe']:
        if not p['subject']:
            module.fail_json(msg='missing required argument: subject')
        if not p['body']:
            module.fail_json(msg='missing required argument: body')
        if module.check_mode:
            module.exit_json(changed=False, recipients=recipients,
                             msg='DRY RUN: would email "%s" to %s through %s' % (p['subject'], ', '.join(recipients), where))
    msg = None
    if not p['probe']:
        try:
            msg = EmailMessage()
            msg['Subject'] = p['subject']
            msg['From'] = p['sender']
            msg['To'] = ', '.join(p['to'])
            if p['cc']:
                msg['Cc'] = ', '.join(p['cc'])
            msg['Date'] = formatdate(localtime=True)
            msg['Message-ID'] = make_msgid()
            msg.set_content(p['body'])
            if p['html']:
                msg.add_alternative(p['html'], subtype='html')
                html_part = msg.get_payload()[-1]
                for img in p['images']:
                    path = str(img.get('path') or '')
                    kind = IMAGE_TYPES.get(os.path.splitext(path)[1].lower())
                    if not kind:
                        module.fail_json(msg='the picture %s is not a PNG, JPEG or GIF file' % path)
                    try:
                        with open(path, 'rb') as f:
                            data = f.read()
                    except (IOError, OSError) as e:
                        module.fail_json(msg='the picture %s cannot be read: %s' % (path, e))
                    html_part.add_related(data, 'image', kind, cid='<%s>' % img.get('cid'), filename=os.path.basename(path))
            for att in p['attachments']:
                path = str(att.get('path') or '')
                name = str(att.get('filename') or '') or os.path.basename(path)
                try:
                    with open(path, 'rb') as f:
                        data = f.read()
                except (IOError, OSError) as e:
                    module.fail_json(msg='the attachment %s cannot be read: %s' % (path, e))
                main_type, sub = FILE_TYPES.get(os.path.splitext(name)[1].lower(), ('application', 'octet-stream'))
                msg.add_attachment(data, maintype=main_type, subtype=sub, filename=name)
        except (ValueError, TypeError) as e:
            module.fail_json(msg='the email could not be built (an address or the subject is not valid): %s' % e)
    context = ssl.create_default_context(cafile=p['ca_path'] or None)
    try:
        if p['security'] == 'ssl':
            smtp = smtplib.SMTP_SSL(p['host'], p['port'], timeout=p['timeout'], context=context)
        else:
            smtp = smtplib.SMTP(p['host'], p['port'], timeout=p['timeout'])
        with smtp:
            smtp.ehlo()
            if p['security'] == 'starttls':
                if not smtp.has_extn('starttls'):
                    module.fail_json(msg='the mail relay %s does not offer STARTTLS: use report_email_security ssl (usually port '
                                         '465), or none if your relay has no encryption at all' % where)
                smtp.starttls(context=context)
                smtp.ehlo()
            if user:
                smtp.login(user, password)
            if p['probe']:
                probe_envelope(smtp, p['sender'], recipients)
                module.exit_json(changed=False, recipients=recipients,
                                 msg='mail relay %s (%s) reachable and ready' % (where, p['security']))
            refused = smtp.send_message(msg, from_addr=p['sender'], to_addrs=recipients)
    except ssl.SSLError as e:
        module.fail_json(msg='TLS with the mail relay %s failed: %s. If its certificate is from your own CA, set '
                             'report_email_ca_path to that CA file.' % (where, e))
    except smtplib.SMTPAuthenticationError as e:
        module.fail_json(msg='the mail relay %s refused the login (SMTP relay credential): %s' % (where, e.smtp_code))
    except smtplib.SMTPRecipientsRefused as e:
        module.fail_json(msg='the mail relay %s refused %s: %s' %
                             (where, 'recipient(s)' if p['probe'] else 'every recipient', ', '.join(e.recipients)))
    except (smtplib.SMTPException, OSError) as e:
        module.fail_json(msg='could not %s through %s: %s' % ('reach the mail relay' if p['probe'] else 'send the email', where, e))
    accepted = [r for r in recipients if r not in refused]
    module.exit_json(changed=True, recipients=accepted, refused=sorted(refused),
                     msg='emailed "%s" to %s%s' % (p['subject'], ', '.join(accepted),
                                                    ' (refused: %s)' % ', '.join(sorted(refused)) if refused else ''))


if __name__ == '__main__':
    main()
