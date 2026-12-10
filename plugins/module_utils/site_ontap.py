# -*- coding: utf-8 -*-
"""NetApp ONTAP's REST API, the parts every ONTAP module shares: why a cluster could not be reached (and what to do), an
ONTAP error body as one line, the TLS context. Moved out of roles/ontap_report/library/site_ontap_collect.py (1.123.0), so
site_ontap_volume (NetApp - expand a volume) says the same things the same way."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import json
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, HTTPSHandler
import socket
import ssl

try:
    from urllib.request import getproxies, proxy_bypass
except ImportError:                      # Python 2
    from urllib import getproxies, proxy_bypass


class Unreachable(Exception):
    """The cluster itself cannot be reached (not just one query). kind: timeout, dns, refused, tls, auth, other."""

    def __init__(self, msg, kind="other"):
        Exception.__init__(self, msg)
        self.kind = kind


def kind_of(e):
    """What sort of network failure an exception from urlopen is."""
    reason = getattr(e, "reason", e)
    text = str(reason)
    if isinstance(reason, socket.timeout) or "timed out" in text.lower():
        return "timeout"
    if isinstance(reason, socket.gaierror) or "Name or service not known" in text or "nodename nor servname" in text \
            or "Temporary failure in name resolution" in text:
        return "dns"
    if isinstance(reason, ssl.SSLError) or isinstance(reason, getattr(ssl, "CertificateError", ssl.SSLError)) or "SSL" in text \
            or "CERTIFICATE" in text:
        return "tls"
    if "refused" in text.lower() or "No route to host" in text or "unreachable" in text.lower():
        return "refused"
    return "other"


TLS_HINTS = (
    ("CERTIFICATE_VERIFY_FAILED", "the cluster's certificate is not trusted: set ontap_ca_path to its CA file, or "
                                  "ontap_validate_certs: false (docs/NETAPP.md). A curl with -k skips this check"),
    ("ostname mismatch", "the address is not one of the names on the cluster's certificate: list the cluster by the name its "
                         "certificate has, or ontap_validate_certs: false"),
    ("doesn't match", "the address is not one of the names on the cluster's certificate: list the cluster by the name its "
                      "certificate has, or ontap_validate_certs: false"),
    ("UNSAFE_LEGACY_RENEGOTIATION_DISABLED", "this ONTAP's TLS is older than the execution environment allows: "
                                             "ontap_tls_legacy: true (or update ONTAP)"),
    ("KEY_TOO_SMALL", "the cluster's key is smaller than the execution environment allows: ontap_tls_legacy: true, or a new "
                      "certificate on the cluster (security certificate create)"),
    ("MD_TOO_WEAK", "the cluster's certificate is signed with SHA-1: ontap_tls_legacy: true, or a new certificate on the cluster"),
    ("WRONG_VERSION_NUMBER", "that port does not speak HTTPS: give the cluster management address (port 443)"),
    ("UNSUPPORTED_PROTOCOL", "the cluster offers only TLS versions the execution environment refuses: ontap_tls_legacy: true, "
                             "or allow TLS 1.2 on the cluster (security config modify -supported-protocols)"),
    ("HANDSHAKE_FAILURE", "the cluster and the execution environment share no cipher: ontap_tls_legacy: true, or check the "
                          "cluster's security config (FIPS)"),
)


def proxy_for(url):
    """The proxy urllib sends this URL through (https_proxy in the environment, not in no_proxy), or ''."""
    try:
        host = url.split("://", 1)[-1].split("/", 1)[0].rsplit("@", 1)[-1]
        scheme = url.split("://", 1)[0] if "://" in url else "https"
        proxy = getproxies().get(scheme, "")
        if proxy and not proxy_bypass(host.split(":")[0]):
            return proxy
    except Exception:  # pylint: disable=broad-except
        pass
    return ""


def explain(text, kind, address, timeout):
    """The reason a cluster could not be read, with what to do."""
    hint = ""
    if kind == "tls":
        hint = next((h for k, h in TLS_HINTS if k in text), "a TLS problem between the execution environment and the cluster")
    elif kind == "dns":
        hint = ("the name does not resolve where the job runs (the AAP execution node's container, not your shell): "
                "use the name DNS knows there, or the IP address")
    elif kind == "timeout":
        hint = ("no answer within %s s, asked twice: a firewall between the AAP execution node and the cluster's "
                "management address on port 443, or a slow cluster (ontap_timeout: 120)" % timeout)
    elif kind == "refused":
        hint = "nothing answered on port 443 from the AAP execution node: the cluster management address, a firewall"
    proxy = proxy_for(address if "://" in address else "https://" + address)
    if proxy and kind in ("timeout", "refused", "other", "tls"):
        hint += ("; it went through the proxy %s (https_proxy where the job runs): add the cluster to no_proxy"
                 % proxy.split("@")[-1])
    return text + (" - " + hint if hint else "")


def error_text(code, body):
    """An ONTAP error body ({"error": {"message", "code", "target"}}) as one line."""
    try:
        e = json.loads(body or "{}").get("error") or {}
        msg = e.get("message") or ""
        if e.get("target"):
            msg += " (%s)" % e["target"]
        return "HTTP %s: %s" % (code, msg) if msg else "HTTP %s" % code
    except (ValueError, AttributeError):
        return "HTTP %s" % code


def ssl_context(validate_certs=True, ca_path=None, tls_legacy=False):
    """The TLS context for the clusters: their certificates checked (against ca_path, or the execution environment's trust),
    or not; tls_legacy for older ONTAP whose TLS the execution environment refuses by default."""
    if validate_certs:
        context = ssl.create_default_context(cafile=ca_path or None)
    else:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if tls_legacy:
        context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        try:
            context.set_ciphers("DEFAULT:@SECLEVEL=1")
        except ssl.SSLError:                 # FIPS: the policy decides
            pass
    return context


class Failed(Exception):
    """ONTAP answered, but not with what was asked."""
    def __init__(self, message, code=None):
        super(Failed, self).__init__(message)
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    """A cluster that answers with a redirect is not followed: the account would go to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Failed("the cluster answered with a redirect (HTTP %s to %s): give its management address itself in ontap_clusters"
                     % (code, str(newurl).split("?")[0][:120]))


class Client(object):
    """One configured management endpoint. Only reads may be retried."""

    def __init__(self, address, user, password, context, timeout, opener=None):
        self.address, self.timeout = address, timeout
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (user, password)).encode("utf-8")).decode("ascii")
        self.opener = opener or build_opener(HTTPSHandler(context=context), NoRedirect())

    def call(self, method, path, query=None, body=None, with_date=False):
        if not path.startswith("/api/"):
            raise Failed("ONTAP returned an invalid API path")
        url = (self.address if "://" in self.address else "https://" + self.address).rstrip("/") + path
        if query:
            url += "?" + urlencode(query, safe="*,.:=")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = Request(url, data=data, headers={"Authorization": self.auth, "Accept": "application/json", "Content-Type": "application/json"})
        req.get_method = lambda: method
        tries = 0
        while True:
            try:
                r = self.opener.open(req, timeout=self.timeout)
                code, text = r.getcode(), r.read().decode("utf-8", "replace")
            except HTTPError as e:
                code, text = e.code, e.read().decode("utf-8", "replace")
            except (URLError, ssl.SSLError, OSError, HTTPException) as e:
                kind = kind_of(e)
                if kind == "timeout" and method == "GET" and tries < 1:      # a change is never sent twice
                    tries += 1
                    continue
                raise Unreachable(str(getattr(e, "reason", e)) or e.__class__.__name__, kind)
            if code == 401:
                raise Unreachable("the ONTAP account was refused (HTTP 401): check the NetApp ONTAP credential", "auth")
            if code >= 300:
                raise Failed(error_text(code, text) + (" - the account's ONTAP role may not allow this" if code == 403 else ""), code)
            try:
                result = json.loads(text or "{}")
                if method == "DELETE" and code == 202 and not (
                        isinstance(result, dict) and isinstance(result.get("job"), dict) and result["job"].get("uuid")):
                    raise Failed("ONTAP accepted the deletion but did not return a job UUID to verify")
                if not isinstance(result, dict):
                    raise Failed("ONTAP returned an unexpected JSON response")
                return (result, r.headers.get("Date")) if with_date else result
            except ValueError:
                raise Failed("not JSON: " + (text or "")[:200])

    def records(self, path, fields, **query):
        out, q, pages = [], dict(query, fields=fields, max_records="1000"), 0
        data = self.call("GET", path, q)
        while True:
            if data.get("errors") or data.get("error"):    # a partial answer (some nodes did not answer): never taken as the whole list
                e = (data.get("errors") or [data.get("error")])[0] or {}
                raise Failed("ONTAP answered %s only in part: %s" % (path, e.get("message") or e))
            batch = data.get("records")
            if not isinstance(batch, list) or not all(isinstance(rec, dict) for rec in batch):
                raise Failed("ONTAP returned an incomplete record list for " + path)
            if data.get("num_records", len(batch)) != len(batch):
                raise Failed("ONTAP returned an incomplete record list for " + path)
            out.extend(batch)
            nxt = ((data.get("_links") or {}).get("next") or {}).get("href")
            if "next" in (data.get("_links") or {}) and not nxt:
                raise Failed("ONTAP returned an invalid next link for " + path)
            pages += 1
            if not nxt:                             # an empty page with a next link is followed too (a timed collection)
                return out
            if pages >= 1000:
                raise Failed("%s has more than 1000 pages: not read whole" % path)
            p, _, qs = nxt.partition("?")
            if p and p != path:
                raise Failed("ONTAP returned a next link outside " + path)
            data = self.call("GET", path, dict(parse_qsl(qs, keep_blank_values=True)))

    def wait(self, answer, seconds):
        """A change answered 202 with a job: wait for it -> '' (done) or why not"""
        job = (answer or {}).get("job") or {}
        if not job.get("uuid"):
            return ""
        end = time.time() + seconds
        while True:
            j = self.call("GET", "/api/cluster/jobs/" + job["uuid"], {"fields": "state,message,code"})
            st = j.get("state")
            if st == "success":
                return ""
            if st in ("failure", "error"):
                return "ONTAP's job failed: %s" % (j.get("message") or j.get("code") or st)
            if time.time() > end:
                return "ONTAP's job %s did not finish within %d s (it may still finish: read the volume again)" % (job["uuid"], seconds)
            time.sleep(1)
