#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The certificates the PKI issued for the renewal's CSRs, found on the catalog requests that carry them
(cert_renew_servicenow: catalog). Runs on the AAP side (the execution environment) - the hosts never get
the ServiceNow credential. A certificate counts only when its public key is the CSR's: whatever else is
attached to a request is never taken for it."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_cert_issued
short_description: Find the issued certificate of each pending CSR on its ServiceNow catalog request
description:
  - For each pending CSR (made by the certificate renewal on a Linux or Windows host), finds the catalog
    request (RITM) that carries it - by the CSR's name in the order, as the renewal does - and reads what
    the PKI put there - the files attached to the RITM, to its attachment questions, to its REQ or to its
    catalog tasks (SCTASK), and the certificates pasted into the work notes or comments of the RITM or its tasks.
  - A file may hold one certificate or several, as text (PEM) or binary (DER), a PKCS7 bundle (.p7b) or a
    zip of them. The certificate whose public key is the CSR's is the issued one; the CA certificates with
    it are its chain. A certificate for another key is listed, never used.
  - A chain that is not all there (the PKI sent only the .cer) is completed from C(ca_bundle) - a CA bundle in your
    repository, e.g. the DoD PKI's PKCS7 bundle: only the CAs that signed it, up to the root, not expired, each checked
    by its signature. The CAs on the request come first.
  - Says what still stands in the way of installing it (C(problems)) - not valid yet, expired or valid
    for too few days, names the old certificate had and this one lacks. The hosts check the rest.
  - Only reads ServiceNow: also in check mode.
options:
  url: {description: The instance (https://...)., type: str, required: true}
  username: {description: The API account., type: str, required: true}
  password: {description: Its password., type: str, required: true, no_log: true}
  validate_certs: {description: Check the instance's certificate., type: bool, default: true}
  ca_path: {description: A CA bundle for the instance's certificate., type: path}
  timeout: {description: Seconds per request., type: int, default: 30}
  pending:
    description: >-
      The CSRs waiting for their certificate - key (any unique text), host, stem (the CSR's name in the order
      without the date and the extension), expires (the old certificate's expiry), csr (the PEM text), names
      (the old certificate's subjectAltName, as the renewal wrote them). csr_from_request true and no csr (vCenter,
      an ESXi host: the key and the CSR never leave it) - the CSR is read from the request itself, the file named
      stem + 8 hex + -expYYYYMMDD (.csr or .txt) that the renewal attached. ritm (a number, RITM0012345, or a list of
      them) - those requests only, instead of the one found by the CSR's name and expiry; with a CSR on the host (Linux,
      Windows) the request need not carry it - opened by hand, ordered any way: the certificate there whose public key is
      this CSR's is the one.
    type: list
    elements: dict
    default: []
  target_ritm: {description: List VMware CSR targets on this requested item., type: str}
  reorder_states: {description: "A request in one of these states (Closed Incomplete, Closed Skipped) holds no certificate to install.", type: list, elements: str, default: ['4', '7']}
  exts: {description: The attachments read (their extension)., type: list, elements: str, default: [cer, crt, pem, der, p7b, p7c, p7, cert, zip, txt]}
  max_bytes: {description: A bigger attachment is not read., type: int, default: 1048576}
  journal: {description: Also look for certificates pasted into the request's work notes and comments., type: bool, default: true}
  min_days: {description: The issued certificate must be valid at least this many more days., type: int, default: 30}
  fewer_names: {description: "Install a certificate that lacks names the old one had (false: held for a person).", type: bool, default: false}
  ca_bundle: {description: "A CA bundle file (.p7b DER or PEM, .pem, .cer, or a zip of them) that completes a chain the request lacks; empty = none.", type: str, default: ''}
author: site automation
'''

RETURN = r'''
issued:
  description: >-
    One entry per pending CSR - key, host, stem, status (issued, waiting, not ordered, not found (ritm), not on it (ritm: no certificate there for this key), closed, failed),
    reason, ritm, ritm_sys_id, ritm_state, request_sys_id, csr_file (csr_from_request), read (where it looked), others (certificates there for
    another key), and when issued - cert (pem, subject, issuer, serial, sha1, sha256, not_before, not_after,
    days, names, key, ca), chain (pem, subject, issuer, sha1, self_signed, from_bundle - in order from the issuer up),
    source (the file or note it came from), problems (why it must wait for a person; empty = it may be installed).
  type: list
  returned: always
'''

import base64
import datetime
import hashlib
import io
import ipaddress
import json
import re
import warnings
import zipfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url

try:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, pkcs7
    HAS_CRYPTO = True
except ImportError:          # the module says so (ansible-core itself needs cryptography: every EE has it)
    HAS_CRYPTO = False

PEM_BLOCK = re.compile(r'-----BEGIN (CERTIFICATE|PKCS7|X509 CERTIFICATE|TRUSTED CERTIFICATE)-----\s+([A-Za-z0-9+/=\s]+?)-----END \1-----')
B64_ONLY = re.compile(r'^[A-Za-z0-9+/=\s]+$')
RITM_STATES = {"-5": "Pending", "1": "Open", "2": "Work in Progress", "3": "Closed Complete", "4": "Closed Incomplete",
               "7": "Closed Skipped"}


class SnError(Exception):
    pass


def norm_name(name):
    """A subjectAltName as a renewal wrote it - Linux 'DNS:a' / 'IP:192.0.2.1'; Windows the value alone, 'a' /
    '192.0.2.1' (its certreq form 'dns=a' too) - or as read here, in one form to compare: 'dns:a', 'ip:192.0.2.1'
    (an address in its usual form, IPv6 shortened), 'email:x', 'uri:x'."""
    s = str(name or '').strip()
    m = re.match(r'^(DNS|IP Address|IP|ipaddress|email|URI|url|dns)\s*[:=]\s*(.*)$', s, re.I)
    if not m:
        # the value alone: its kind from its form
        try:
            return 'ip:' + str(ipaddress.ip_address(s))
        except ValueError:
            pass
        if '://' in s:
            return 'uri:' + s
        if '@' in s:
            return 'email:' + s
        return 'dns:' + s.lower().rstrip('.')
    kind, value = m.group(1).strip().lower(), m.group(2).strip()
    kind = {'ip address': 'ip', 'ipaddress': 'ip', 'url': 'uri'}.get(kind, kind)
    if kind == 'ip':
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            value = value.lower()
    elif kind == 'dns':
        value = value.lower().rstrip('.')
    return '%s:%s' % (kind, value)


def _utc(cert, which):
    v = getattr(cert, which + '_utc', None)       # cryptography 42 and later
    if v is None:
        v = getattr(cert, which).replace(tzinfo=None)
    return v.replace(tzinfo=None)


def cert_names(cert):
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    out = []
    for g in ext:
        if isinstance(g, x509.DNSName):
            out.append('dns:' + g.value.lower().rstrip('.'))
        elif isinstance(g, x509.IPAddress):
            out.append('ip:' + str(g.value))
        elif isinstance(g, x509.RFC822Name):
            out.append('email:' + g.value)
        elif isinstance(g, x509.UniformResourceIdentifier):
            out.append('uri:' + g.value)
    return out


def is_ca(cert):
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def spki(obj):
    """The public key, written the one way (SubjectPublicKeyInfo, DER): the same key always gives the same bytes."""
    return obj.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def key_text(cert):
    k = cert.public_key()
    if isinstance(k, rsa.RSAPublicKey):
        return 'RSA %d-bit' % k.key_size
    if isinstance(k, ec.EllipticCurvePublicKey):
        return 'EC %s' % k.curve.name
    return type(k).__name__


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def describe(cert, now=None):
    """What the hosts and the report need of a certificate."""
    now = now or utcnow()
    nb, na = _utc(cert, 'not_valid_before'), _utc(cert, 'not_valid_after')
    der = cert.public_bytes(Encoding.DER)
    return {'pem': cert.public_bytes(Encoding.PEM).decode('ascii'),
            'subject': cert.subject.rfc4514_string(), 'issuer': cert.issuer.rfc4514_string(),
            'serial': '%X' % cert.serial_number,
            'sha1': hashlib.sha1(der).hexdigest().upper(), 'sha256': hashlib.sha256(der).hexdigest(),
            'not_before': nb.strftime('%Y-%m-%d %H:%M UTC'), 'not_after': na.strftime('%Y-%m-%d %H:%M UTC'),
            'not_before_epoch': int((nb - datetime.datetime(1970, 1, 1)).total_seconds()),
            'not_after_epoch': int((na - datetime.datetime(1970, 1, 1)).total_seconds()),
            'days': int((na - now).total_seconds() // 86400), 'names': cert_names(cert), 'key': key_text(cert),
            'ca': is_ca(cert), 'self_signed': cert.subject == cert.issuer}


def certs_in(data, depth=0):
    """Every certificate in a file's bytes: PEM blocks (certificates, PKCS7), else binary DER - a certificate or
    a PKCS7 bundle - or text that is only base64 (a .cer without its BEGIN line), or a zip of such files."""
    if depth > 1:
        return []
    if data[:4] == b'PK\x03\x04':
        out = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist()[:50]:
                    if not info.is_dir() and info.file_size <= 1048576:
                        out.extend(certs_in(z.read(info), depth + 1))
        except (zipfile.BadZipfile, RuntimeError, ValueError):     # encrypted, broken
            return []
        return out
    text = data.decode('utf-8', 'replace')
    blocks = PEM_BLOCK.findall(text)
    if blocks:
        out = []
        for kind, body in blocks:
            der = _b64(body)
            if der is not None:
                out.extend(_der_certs(der, kind == 'PKCS7'))
        return out
    stripped = text.strip()
    if stripped and B64_ONLY.match(stripped) and len(stripped) > 100:
        der = _b64(stripped)
        if der is not None:
            got = _der_certs(der)
            if got:
                return got
    return _der_certs(data)


def _b64(body):
    try:
        return base64.b64decode(re.sub(r'\s+', '', body), validate=True)
    except (ValueError, TypeError):
        return None


def _tlv(data, i):
    """One DER element at i -> (tag, start of its value, end of it); definite lengths only."""
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7f
        if not k or k > 4:
            raise ValueError('indefinite or too long a length')
        n = int.from_bytes(data[i:i + k], 'big')
        i += k
    if i + n > len(data):
        raise ValueError('cut short')
    return tag, i, i + n


def p7_split(der):
    """The certificates of a PKCS7 SignedData, each read on its own: one the library cannot read (the DoD bundle has
    an old one with a NULL in its algorithm) does not lose the others, as the library's PKCS7 reader would."""
    out = []
    try:
        _, i, _ = _tlv(der, 0)                     # ContentInfo
        _, _, i = _tlv(der, i)                     # contentType (the OID); i: after it
        _, i, _ = _tlv(der, i)                     # [0] content
        _, i, end = _tlv(der, i)                   # SignedData
        while i < end:
            tag, v, e = _tlv(der, i)
            if tag == 0xA0:                        # [0] certificates
                while v < e:
                    _, cv, ce = _tlv(der, v)
                    try:
                        with warnings.catch_warnings():
                            warnings.simplefilter('ignore')
                            out.append(x509.load_der_x509_certificate(der[v:ce]))
                    except Exception:
                        pass
                    v = ce
                break
            i = e
    except (ValueError, IndexError):
        raise ValueError('not a PKCS7 bundle')
    if not out:
        raise ValueError('no certificate in the PKCS7 bundle')
    return out


def _der_certs(der, p7_first=False):
    one = lambda b: [x509.load_der_x509_certificate(b)]     # noqa: E731
    loaders = [pkcs7.load_der_pkcs7_certificates, p7_split, one] if p7_first else [one, pkcs7.load_der_pkcs7_certificates, p7_split]
    for load in loaders:
        try:
            with warnings.catch_warnings():       # a .p7b in BER, as openssl and many PKIs write it: read all the same
                warnings.simplefilter('ignore')
                return list(load(der))
        except Exception:      # not this kind - cryptography raises ValueError or its own errors
            continue
    return []


def signed_by(cert, ca):
    """True when ca's key signed cert (its name is cert's issuer too)."""
    try:
        cert.verify_directly_issued_by(ca)
        return True
    except AttributeError:          # cryptography before 40: the key identifiers, when both are there
        try:
            aki = cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
            ski = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
            return aki is None or aki == ski
        except x509.ExtensionNotFound:
            return True
    except Exception:               # another key, another name, an algorithm this system refuses
        return False


def chain_for(leaf, others, bundle=(), now=None):
    """The CA certificates that make the leaf's chain, from its issuer up (by subject and issuer names) - those that
    came with it first; then, where they end before a root, the CA bundle's (by name and signature, not expired).
    -> [(certificate, from the bundle)] when a bundle is given, else [certificate]."""
    now = now or utcnow()
    out, cur, seen = [], leaf, set()
    while cur.subject != cur.issuer:
        nxt = next((c for c in others if c.subject == cur.issuer and is_ca(c) and spki(c) not in seen), None)
        from_bundle = nxt is None
        if from_bundle:
            nxt = next((c for c in bundle if c.subject == cur.issuer and is_ca(c) and spki(c) not in seen
                        and _utc(c, 'not_valid_after') > now and signed_by(cur, c)), None)
        if nxt is None:
            break
        seen.add(spki(nxt))
        out.append((nxt, from_bundle))
        cur = nxt
    return out if bundle else [c for c, _ in out]


def load_bundle(path):
    """The CA certificates of the CA bundle file (any form certs_in reads), each once."""
    with open(path, 'rb') as fh:
        data = fh.read()
    out, seen = [], set()
    for c in certs_in(data):
        der = c.public_bytes(Encoding.DER)
        if is_ca(c) and der not in seen:
            seen.add(der)
            out.append(c)
    return out


def journal_pem(text):
    """Certificates pasted into a work note or comment (the PEM blocks in the text)."""
    out = []
    for kind, body in PEM_BLOCK.findall(text or ''):
        der = _b64(body)
        if der is not None:
            out.extend(_der_certs(der, kind == 'PKCS7'))
    return out


def problems_of(desc, old_names, min_days, fewer_names, now_epoch):
    out = []
    if desc['not_before_epoch'] > now_epoch + 3600:
        out.append('not valid yet: from %s' % desc['not_before'])
    if desc['days'] < 0:
        out.append('expired on %s' % desc['not_after'])
    elif desc['days'] < min_days:
        out.append('valid only %d more days, until %s (cert_install_min_days: %d)' % (desc['days'], desc['not_after'], min_days))
    want = [norm_name(n) for n in old_names or []]
    lacks = [n for n in want if n not in desc['names']]
    if lacks and not fewer_names:
        out.append('the old certificate had names this one lacks: %s (cert_install_fewer_names: true installs it anyway)'
                   % ', '.join(lacks))
    return out


class Sn(object):
    def __init__(self, m):
        self.m = m
        p = m.params
        self.base = p['url'].rstrip('/')
        self.opts = dict(url_username=p['username'], url_password=p['password'], force_basic_auth=True,
                         validate_certs=p['validate_certs'], timeout=p['timeout'])
        if p['ca_path']:
            self.opts['ca_path'] = p['ca_path']
        self.seen = {}

    def get(self, path, query=None, raw=False):
        url = self.base + path + (('?' + urlencode(query)) if query else '')
        if (url, raw) in self.seen:         # only reads: a request named for every renewal is read once
            return self.seen[(url, raw)]
        self.seen[(url, raw)] = got = self._get(url, path, raw)
        return got

    def _get(self, url, path, raw):
        try:
            r = open_url(url, method='GET', headers={'Accept': '*/*' if raw else 'application/json'}, **self.opts)
            body = r.read()
        except HTTPError as e:
            why = ''
            try:
                err = json.loads(e.read() or b'{}').get('error') or {}
                why = ': ' + ' - '.join(x for x in (err.get('message'), err.get('detail')) if x)
            except Exception:
                pass
            raise SnError('HTTP %s from %s%s' % (e.code, path, why))
        except (URLError, IOError, OSError) as e:
            raise SnError('%s: %s' % (path, getattr(e, 'reason', e)))
        if raw:
            return body
        try:
            return json.loads(body or b'{}').get('result')
        except ValueError:
            raise SnError('%s did not answer JSON (a login page? check the instance address)' % path)


def csr_spki(text):
    """A CSR (PEM, text or bytes; the Windows header too) -> its public key, as spki() gives it."""
    if isinstance(text, bytes):
        text = text.decode('ascii', 'replace')
    text = str(text or '').replace('NEW CERTIFICATE REQUEST', 'CERTIFICATE REQUEST')
    return spki(x509.load_pem_x509_csr(text.encode('ascii', 'replace')))


def catalog_query(stem, expires):
    """The same query the renewal uses to find its order (plugins/filter/cert_order_filters.py cert_catalog_query)."""
    m = re.search(r'(\d{4})-(\d{2})-(\d{2})', str(expires or ''))
    q = 'file_nameSTARTSWITH%s' % stem
    if m:
        q += '^file_nameLIKE-exp%s.' % ''.join(m.groups())
    return q + '^table_nameINsc_req_item,ZZ_YYsc_req_item'


def attachments(sn, query, fields):
    offset = 0
    while True:
        rows = sn.get('/api/now/attachment', {'sysparm_query': query + '^ORDERBYsys_id', 'sysparm_fields': fields,
                                               'sysparm_limit': '100', 'sysparm_offset': str(offset)}) or []
        yield from rows
        if len(rows) < 100:
            break
        offset += len(rows)


def ritm_targets(sn, number):
    rows = sn.get('/api/now/table/sc_req_item', {'sysparm_query': 'number=' + number, 'sysparm_fields': 'sys_id',
                                                  'sysparm_limit': '1'}) or []
    if not rows:
        raise SnError("No requested item %s in ServiceNow" % number)
    targets = []
    query = 'table_sys_id=%s^table_nameINsc_req_item,ZZ_YYsc_req_item' % rows[0]['sys_id']
    for row in attachments(sn, query, 'file_name'):
        match = re.fullmatch(r'(.+?)(-machine-ssl)?-[0-9a-f]{8}-exp[0-9]{8}[.](csr|txt)', row['file_name'], re.I)
        if match:
            target = dict(name=match[1].lower(), kind='vcenter' if match[2] else 'esxi')
            if target not in targets:
                targets.append(target)
    return targets


def find_one(sn, p, item, now):
    out = {'key': item.get('key', ''), 'host': item.get('host', ''), 'stem': item.get('stem', ''), 'status': '', 'reason': '',
           'ritm': '', 'ritm_sys_id': '', 'ritm_state': '', 'request_sys_id': '', 'read': [], 'others': [], 'problems': []}
    from_request = bool(item.get('csr_from_request')) and not str(item.get('csr') or '').strip()
    want = None
    if not from_request:
        try:
            want = csr_spki(item.get('csr'))
        except Exception as e:
            out.update(status='failed', reason='the CSR on the host cannot be read (%s)' % e)
            return out
    named = ritm_numbers(item.get('ritm'))
    if named and not from_request:
        # the requests named (Linux, Windows): read as they are - opened by hand, ordered any way, with or without the
        # renewal's CSR on them. The CSR is on the host: the certificate there with its public key is the one.
        ritms, missing = [], []
        for num in named:
            recs = sn.get('/api/now/table/sc_req_item', {'sysparm_query': 'number=%s' % num,
                                                         'sysparm_fields': 'sys_id,number,state,request', 'sysparm_limit': '1'}) or []
            if not recs:
                missing.append(num)
                continue
            r = dict(recs[0])
            req = r.get('request')
            r['request'] = (req.get('value') if isinstance(req, dict) else req) or ''
            ritms.append(r)
        if not ritms:
            out.update(status='not found', reason='no requested item %s in ServiceNow (the number, or the API account may not read it)'
                       % ', '.join(missing))
            return out
        found, live = [], ritms
    elif named:
        # the request named (VMware - certificate install from one request): its own attachments, whatever the expiry
        num = named[0]
        recs = sn.get('/api/now/table/sc_req_item', {'sysparm_query': 'number=%s' % num, 'sysparm_fields': 'sys_id,number',
                                                     'sysparm_limit': '1'}) or []
        if not recs:
            out.update(status='not found', reason='no requested item %s in ServiceNow (the number, or the API account may not read it)' % num)
            return out
        found = [a for a in attachments(sn, 'table_sys_id=%s^table_nameINsc_req_item,ZZ_YYsc_req_item' % recs[0]['sys_id'],
                                             'sys_id,file_name,table_name,table_sys_id')
                 if str(a.get('file_name') or '').lower().startswith(item['stem'].lower())]
    else:
        found = list(attachments(sn, catalog_query(item['stem'], item.get('expires')), 'sys_id,file_name,table_name,table_sys_id'))
    if not (named and not from_request):
        live = by_csr(sn, p, found, item, out)
        if not live:
            return out
    return read_requests(sn, p, item, out, live, found, from_request, want, now)


def ritm_numbers(value):
    """The requests named: RITM0012345, 'ritm0012345, RITM0012346' or a list -> ['RITM0012345', 'RITM0012346']."""
    vals = value if isinstance(value, (list, tuple)) else re.split(r'[\s,;]+', str(value or ''))
    out = []
    for v in vals:
        v = str(v or '').strip().upper()
        if v and v not in out:
            out.append(v)
    return out


def by_csr(sn, p, found, item, out):
    """The requests that carry the CSR (found: its attachments) - those still open or done; [] when none (out says why)."""
    ids = []
    for a in found:
        if a.get('table_sys_id') and a['table_sys_id'] not in ids:
            ids.append(a['table_sys_id'])
    ritms = []
    for sid in ids:
        try:
            r = sn.get('/api/now/table/sc_req_item/%s' % quote(sid), {'sysparm_fields': 'sys_id,number,state,request'})
        except SnError:
            continue          # an attachment question's file, uploaded for an order that was never made
        if r:
            req = r.get('request')
            r['request'] = (req.get('value') if isinstance(req, dict) else req) or ''
            ritms.append(r)
    if not ritms:
        out.update(status='not ordered', reason='no catalog request carries this CSR (%s): ordered by hand, or with an incident? '
                                                'Name its request: cert_install_ritm' % item['stem'])
        return []
    live = [r for r in ritms if str(r.get('state')) not in p['reorder_states']]
    if not live:
        r = sorted(ritms, key=lambda x: x.get('number', ''))[-1]
        out.update(status='closed', ritm=r.get('number', ''), ritm_sys_id=r.get('sys_id', ''),
                   ritm_state=RITM_STATES.get(str(r.get('state')), str(r.get('state'))),
                   reason='its request %s was closed %s: the renewal orders it again' % (r.get('number'), RITM_STATES.get(str(r.get('state')), r.get('state'))))
        return []
    return live


def read_requests(sn, p, item, out, live, found, from_request, want, now):
    """What the PKI put on each request (newest first): the certificate whose public key is want, and its chain."""
    named = bool(ritm_numbers(item.get('ritm'))) and not from_request
    stem = item['stem'].lower()
    csr_named = re.compile(re.escape(stem) + r'[0-9a-f]{8}-exp[0-9]{8}\.(csr|txt)$', re.I)
    exts = set(e.lower().lstrip('.') for e in p['exts'])
    for r in sorted(live, key=lambda x: x.get('number', ''), reverse=True):
        out.update(ritm=r.get('number', ''), ritm_sys_id=r.get('sys_id', ''), request_sys_id=r.get('request', ''),
                   ritm_state=RITM_STATES.get(str(r.get('state')), str(r.get('state'))))
        if from_request:
            # the CSR the renewal attached to this request: its key is the one waiting on vCenter or the host
            mine = [a for a in found if a.get('table_sys_id') == r.get('sys_id') and csr_named.match(str(a.get('file_name') or ''))]
            if not mine:
                out.update(status='failed', reason='%s carries no CSR named %s...-expYYYYMMDD.csr: the key it was ordered for '
                                                   'is unknown' % (out['ritm'], item['stem']))
                continue
            try:
                want = csr_spki(sn.get('/api/now/attachment/%s/file' % quote(mine[0]['sys_id']), raw=True))
                out['csr_file'] = mine[0].get('file_name', '')
            except SnError:
                raise
            except Exception as e:
                out.update(status='failed', reason='the CSR on %s (%s) cannot be read (%s)' % (out['ritm'], mine[0].get('file_name'), e))
                continue
        # the RITM, its REQ, and its catalog tasks (SCTASK: where the PKI team often works the request)
        try:
            tasks = sn.get('/api/now/table/sc_task', {'sysparm_query': 'request_item=%s' % r.get('sys_id'),
                                                      'sysparm_fields': 'sys_id,number', 'sysparm_limit': '20'}) or []
        except SnError:
            tasks = []          # an account that cannot read the tasks: the RITM and the REQ still count
        on = [x for x in [r.get('sys_id'), r.get('request')] + [t.get('sys_id') for t in tasks] if x]
        files = attachments(sn, 'table_sys_idIN' + ','.join(on), 'sys_id,file_name,table_name,table_sys_id,size_bytes')
        cands = []        # (where it came from, [certificates])
        for a in files:
            name = str(a.get('file_name') or '')
            ext = name.rpartition('.')[2].lower() if '.' in name else ''
            if (csr_named.match(name) if from_request else name.lower().startswith(stem)) or ext == 'csr' or ext not in exts:
                continue
            if re.fullmatch(r'(?:linux|windows|vmware(?:-[0-9]+)?)-csr-bundle-[0-9]{8}-[0-9]{4}\.zip', name, re.I):
                continue  # a PKI upload archive contains requests only
            try:
                size = int(a.get('size_bytes') or 0)
            except ValueError:
                size = 0
            if size > p['max_bytes']:
                out['read'].append('%s (not read: %d bytes, over cert_install_max_bytes)' % (name, size))
                continue
            data = sn.get('/api/now/attachment/%s/file' % quote(a['sys_id']), raw=True)
            got = certs_in(data)
            out['read'].append('%s (%s)' % (name, ('%d certificate(s)' % len(got)) if got else 'no certificate in it'))
            cands.append((name, got))
        if p['journal']:
            for table, sid, whose in [('sc_req_item', r['sys_id'], 'its')] + [('sc_task', t['sys_id'], t.get('number', 'its task') + "'s")
                                                                               for t in tasks if t.get('sys_id')]:
                try:
                    j = sn.get('/api/now/table/%s/%s' % (table, quote(sid)),
                               {'sysparm_fields': 'work_notes,comments', 'sysparm_display_value': 'true'}) or {}
                except SnError:
                    continue      # an account that cannot read the journal: the attachments still count
                for field in ('work_notes', 'comments'):
                    got = journal_pem(j.get(field) if isinstance(j.get(field), str) else '')
                    if got:
                        out['read'].append('%s %s (%d certificate(s) pasted)' % (whose, field.replace('_', ' '), len(got)))
                        cands.append(('%s %s' % (whose, field.replace('_', ' ')), got))
        every = [c for _, got in cands for c in got]
        leaf = None
        for where, got in cands:
            for c in got:
                if is_ca(c):
                    continue
                if spki(c) == want:
                    if item.get('match_host'):
                        host = item['host'].lower().rstrip('.')
                        cn = c.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
                        if (not any(attr.value.lower().rstrip('.') == host for attr in cn)
                                and norm_name(host) not in cert_names(c)):
                            continue
                    if leaf is None:
                        leaf, source = c, where
                else:
                    d = describe(c, now)
                    note = '%s (%s, serial %s): not for this key' % (d['subject'], where, d['serial'])
                    if note not in out['others']:
                        out['others'].append(note)
        if leaf is not None:
            desc = describe(leaf, now)
            bundle = p.get('_bundle') or []
            links = chain_for(leaf, [c for c in every if is_ca(c)], bundle, now) if bundle else \
                [(c, False) for c in chain_for(leaf, [c for c in every if is_ca(c)])]
            out.update(status='issued', cert=desc, source=source,
                       chain=[dict(describe(c, now), from_bundle=b) for c, b in links])
            took = [c.subject.rfc4514_string() for c, b in links if b]
            if took:
                out['read'].append('cert_install_ca_bundle (%d CA certificate(s)): the chain\'s %s' % (len(bundle), '; '.join(took)))
            now_epoch = int((now - datetime.datetime(1970, 1, 1)).total_seconds())
            out['problems'] = problems_of(desc, item.get('names'), p['min_days'], p['fewer_names'], now_epoch)
            return out
    if want is None:
        return out          # failed above: no CSR on the request to match a certificate to
    if named:
        nums = ', '.join(r.get('number', '') for r in live)
        out.update(status='not on it', ritm=nums, reason='%s: no certificate there for this renewal\'s key%s' % (
            nums, ('; ' + '; '.join(out['others'])) if out['others'] else ''))
        return out
    out.update(status='waiting', reason='%s (%s): no certificate for this key on it yet%s' % (
        out['ritm'], out['ritm_state'], ('; ' + '; '.join(out['others'])) if out['others'] else ''))
    return out


def main():
    m = AnsibleModule(argument_spec=dict(
        url=dict(type='str', required=True), username=dict(type='str', required=True),
        password=dict(type='str', required=True, no_log=True), validate_certs=dict(type='bool', default=True),
        ca_path=dict(type='path'), timeout=dict(type='int', default=30),
        pending=dict(type='list', elements='dict', default=[]), target_ritm=dict(type='str'),
        reorder_states=dict(type='list', elements='str', default=['4', '7']),
        exts=dict(type='list', elements='str', default=['cer', 'crt', 'pem', 'der', 'p7b', 'p7c', 'p7', 'cert', 'zip', 'txt']),
        max_bytes=dict(type='int', default=1048576), journal=dict(type='bool', default=True),
        min_days=dict(type='int', default=30), fewer_names=dict(type='bool', default=False),
        ca_bundle=dict(type='str', default='')),
        supports_check_mode=True)
    if not HAS_CRYPTO:
        m.fail_json(msg='the Python library cryptography is not in this execution environment (ansible-core needs it: use an EE built on ansible-core)')
    params = dict(m.params)         # the bundle's certificates beside the options (never in m.params: it is echoed back)
    path = (m.params['ca_bundle'] or '').strip()
    if path:
        try:
            params['_bundle'] = load_bundle(path)
        except (IOError, OSError) as e:
            m.fail_json(msg='cert_install_ca_bundle %s cannot be read (%s): the file in your repository (playbooks/files/...), '
                            'or empty for none - docs/CERT_INSTALL.md' % (path, getattr(e, 'strerror', None) or e))
        if not params['_bundle']:
            m.fail_json(msg='cert_install_ca_bundle %s holds no CA certificate: the PKCS7 bundle (.p7b), PEM, or the zip as '
                            'downloaded - docs/CERT_INSTALL.md' % path)
    sn = Sn(m)
    if params.get('target_ritm'):
        try:
            m.exit_json(changed=False, targets=ritm_targets(sn, params['target_ritm']))
        except SnError as e:
            m.fail_json(msg='SA-VMCERT-18: %s' % e)
    now = utcnow()
    out = []
    for item in m.params['pending']:
        try:
            out.append(find_one(sn, params, item, now))
        except SnError as e:
            out.append({'key': item.get('key', ''), 'host': item.get('host', ''), 'stem': item.get('stem', ''),
                        'status': 'failed', 'reason': 'ServiceNow: %s' % e, 'read': [], 'others': [], 'problems': []})
    m.exit_json(changed=False, issued=out)


if __name__ == '__main__':
    main()
