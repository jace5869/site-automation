"""Run ESXCLI commands on a host through an authenticated vCenter session."""
import socket
import ssl
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from ansible.module_utils.six.moves import http_client
from ansible.module_utils.six.moves.urllib.error import HTTPError, URLError
from ansible.module_utils.six.moves.urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler

PRIVILEGE = "Host > CIM > CIM interaction (Host.Cim.CimInteraction)"


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def soap_fault(text):
    """A fault from vCenter (SOAP) or from the host (ExecuteSoap's fault) -> one line; a missing privilege named."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return " ".join(str(text).split())[:300]
    priv = next((e.text for e in root.iter() if _local(e.tag) == "privilegeId" and e.text), "")
    kind = ""
    for e in root.iter():
        for k, v in e.attrib.items():
            if _local(k) == "type" and v and v not in ("ManagedObjectReference",):
                kind = kind or v
    msg = next((e.text for e in root.iter() if _local(e.tag) in ("faultstring", "faultMsg", "localizedMessage") and e.text), "")
    if priv:
        return "the vCenter account lacks the privilege %s on this host (%s is what running esxcli through vCenter needs)" % (
            priv, PRIVILEGE)
    if "NoPermission" in kind or "NoPermission" in msg:
        return "no permission to run esxcli on this host through vCenter - the account needs %s" % PRIVILEGE
    return " ".join(("%s: %s" % (kind, msg) if kind and kind not in msg else msg or kind or text).split())[:300]


class EsxcliFault(RuntimeError):
    """esxcli through vCenter failed: the message in words, and for vm_hostnet_raw the request sent and the fault as it came."""

    def __init__(self, msg, request="", detail=""):
        RuntimeError.__init__(self, msg)
        self.request = request
        self.detail = detail


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Esxcli(object):
    """esxcli on the hosts through vCenter, as SOAP on pyVmomi's logged-in session (pyVmomi has no binding for
    RetrieveManagedMethodExecuter and ExecuteSoap)."""

    def __init__(self, si, address, port, validate_certs, timeout):
        stub = si._stub
        self.url = "https://%s:%s/sdk" % (address if ":" not in address else "[%s]" % address, port)
        self.cookie = str(getattr(stub, "cookie", "") or "").split(";")[0]
        self.action = "urn:vim25/%s" % str(getattr(stub, "versionId", "") or "").strip('"').split("/")[-1]
        ctx = ssl.create_default_context() if validate_certs else ssl._create_unverified_context()
        self.opener = build_opener(HTTPSHandler(context=ctx), _NoRedirect())
        self.timeout = timeout
        self.mme = {}

    def _why(self, e):
        if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e).lower():
            return "no answer within %s seconds (the setting timeout)" % self.timeout
        return str(e) or e.__class__.__name__

    def _soap(self, body):
        env = ('<?xml version="1.0" encoding="UTF-8"?><soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
               'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
               '<soapenv:Body>%s</soapenv:Body></soapenv:Envelope>' % body)
        req = Request(self.url, data=env.encode("utf-8"))
        req.add_header("Content-Type", "text/xml; charset=utf-8")
        req.add_header("SOAPAction", self.action)
        req.add_header("Cookie", self.cookie)
        try:
            return self.opener.open(req, timeout=self.timeout).read().decode("utf-8")
        except HTTPError as e:                          # a SOAP fault comes as HTTP 500
            text = e.read().decode("utf-8", "replace")
            raise EsxcliFault(soap_fault(text), body, text[:3000])
        except URLError as e:
            raise EsxcliFault("vCenter did not answer: %s" % self._why(e.reason), body)
        except (OSError, http_client.HTTPException) as e:      # a read timeout, a dropped connection: outside URLError
            raise EsxcliFault("vCenter did not answer: %s" % self._why(e), body)

    def executer(self, moid):
        if moid not in self.mme:
            res = ET.fromstring(self._soap('<RetrieveManagedMethodExecuter xmlns="urn:vim25"><_this type="HostSystem">%s</_this>'
                                           '</RetrieveManagedMethodExecuter>' % escape(moid)))
            rv = next((e for e in res.iter() if _local(e.tag) == "returnval"), None)
            if rv is None or not rv.text:
                raise RuntimeError("vCenter gave no esxcli executer for this host")
            self.mme[moid] = (rv.get("type") or "ManagedMethodExecuter", rv.text)
        return self.mme[moid]

    def call(self, host_moid, moid, method, args):
        """One method of the host's dynamic types through ExecuteSoap: the answer's XML (a fault raises EsxcliFault, in words)."""
        kind, mme = self.executer(host_moid)
        argx = "".join("<argument><name>%s</name><val>%s</val></argument>" % (escape(n), escape("<%s>%s</%s>" % (n, escape(str(v)), n)))
                       for n, v in args)
        body = ('<ExecuteSoap xmlns="urn:vim25"><_this type="%s">%s</_this><moid>%s</moid><version>urn:vim25/5.0</version>'
                '<method>%s</method>%s</ExecuteSoap>' % (escape(kind), escape(mme), escape(moid), escape(method), argx))
        res = ET.fromstring(self._soap(body))
        fault = next((e for e in res.iter() if _local(e.tag) == "fault"), None)
        if fault is not None:
            msg = next((e.text for e in fault.iter() if _local(e.tag) == "faultMsg"), "") or ""
            detail = next((e.text for e in fault.iter() if _local(e.tag) == "faultDetail"), "") or ""
            raise EsxcliFault(soap_fault(detail) if detail else msg or "esxcli failed", body, ET.tostring(fault, encoding="unicode")[:3000])
        resp = next((e for e in res.iter() if _local(e.tag) == "response"), None)
        return resp.text if resp is not None and resp.text else ""

    def run(self, host_moid, command, args):
        """esxcli <command> on the host: the answer's XML (a fault raises EsxcliFault, in words)."""
        ns = command.split(".")
        return self.call(host_moid, "ha-cli-handler-" + "-".join(ns[:-1]), "vim.EsxCLI." + command, args)
