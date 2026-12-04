# -*- coding: utf-8 -*-
"""The names an ESXi host's certificate must carry (CN = its FQDN; SANs: the FQDN, the short name, the management
IP addresses), read through vCenter; a missing DNS domain set from the host's vCenter name (fix_host_domain). Shared
since 1.157.0 by site_vmware_certs (the CSR the host makes through vCenter's API) and site_vmware_esxi_ssh (the CSR
made with the host's own openssl over SSH)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import ipaddress
import os
import re
import sys

try:
    from ansible.module_utils.site_vmware_cert_verify import coded_error
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from site_vmware_cert_verify import coded_error  # type: ignore

try:
    from ansible.module_utils.site_esxcli import Esxcli
    from ansible.module_utils.site_vmware_maint import _safe_attr, fault_text
except ImportError:                                      # the tests: the role's module_utils by path
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "roles", "vmware_vm", "module_utils"))
    from site_esxcli import Esxcli  # type: ignore
    from site_vmware_maint import _safe_attr, fault_text  # type: ignore

try:
    from pyVmomi import vim
except ImportError:
    vim = None


def _ip(value):
    try:
        return ipaddress.ip_address((value or "").split("%", 1)[0])
    except ValueError:
        return None


def _required_sans(name, hostname, addresses, kinds):
    """Return typed SANs and the FQDN for the CN."""
    hostname = (hostname or "").strip().rstrip(".")
    if _ip(hostname):
        hostname = ""
    ips = [addr for addr in map(_ip, addresses) if addr is not None and not addr.is_unspecified]
    names = {"fqdn": ["dns:" + hostname] if "." in hostname else [],
             "short": ["dns:" + hostname.split(".")[0]] if hostname else [],
             "ip": ["ip:" + str(addr) for addr in ips] if any(addr.version == 4 for addr in ips) else []}
    unavailable = [kind for kind in kinds if not names[kind]]
    if unavailable:
        raise RuntimeError("SA-VMCERT-23: %s has no configured %s to request in its SAN. Fix: Check VMware DNS and "
                           "management network settings, or set vmware_cert_request_san to the names the host gives."
                           % (name, ", ".join(unavailable)))
    if not names["fqdn"]:
        raise RuntimeError("SA-VMCERT-23: %s has no configured FQDN to use as its CSR CN. Fix: Check VMware DNS settings." % name)
    return list(dict.fromkeys(san for kind in kinds for san in names[kind])), hostname


def _host(content, name):
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
    try:
        found = [h for h in view.view if h.name == name]
    finally:
        view.Destroy()
    if not found:
        raise RuntimeError("vCenter has no host %s (any more)" % name)
    if len(found) != 1:
        raise RuntimeError(coded_error("SA-VMCERT-20", "multiple hosts named %s in vCenter" % name))
    return found[0]


def _esxi_dns(host):
    dns = _safe_attr(host, "config", "network", "dnsConfig")
    if dns is None:
        return None, "", "", False
    label = str(_safe_attr(dns, "hostName", default="") or "").strip().rstrip(".")
    domain = str(_safe_attr(dns, "domainName", default="") or "").strip().strip(".")
    return dns, label, domain, bool(_safe_attr(dns, "dhcp", default=False))


def _esxi_fix_host_domain(content, esxi, check_mode, si, address, port, validate_certs, timeout, find_host=None, esxcli=None):
    """Set a missing ESXi DNS domain (or lower-case hostName) from the host's vCenter FQDN via
    UpdateDnsConfig or ESXCLI for an AD-joined host, then re-read the host. Returns (esxi, changed, note).
    find_host / esxcli: the caller's own (site_vmware_certs keeps module-level ones its tests replace)."""
    find_host = find_host or _host
    esxcli = esxcli or Esxcli
    dns, cur_host, cur_domain, dhcp = _esxi_dns(esxi)
    if dns is None:
        return esxi, False, ""
    needs_domain = not cur_domain
    needs_case = bool(cur_host) and cur_host != cur_host.lower()
    if not needs_domain and not needs_case:
        return esxi, False, ""
    vc_name = str(getattr(esxi, "name", "") or "").strip().rstrip(".")
    parts = vc_name.split(".", 1) if vc_name and "." in vc_name and not _ip(vc_name) else []
    vc_label = parts[0] if len(parts) == 2 else ""
    vc_domain = parts[1] if len(parts) == 2 else ""
    # every DNS label must be present: "esx01..example.mil" or ".example.mil" is not an FQDN (review 1.153.0)
    vc_is_fqdn = bool(vc_label and vc_domain and all(vc_domain.split(".")) and not re.search(r"\s", vc_name))
    want_host = vc_label.lower()
    want_domain = vc_domain.lower()
    cmd = ("esxcli system hostname set --fqdn=%s" % vc_name.lower()
           if vc_is_fqdn else "esxcli system hostname set --host=%s --domain=<domain>" % (cur_host.lower() or "<host>"))
    if dhcp:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s uses DHCP DNS (dnsConfig.dhcp=true) - DNS domain not changed. Run on the host: %s"
                % (esxi.name, cmd))
    if not vc_is_fqdn:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s vCenter name is not an FQDN - DNS domain not changed. Run on the host: %s"
                % (esxi.name, cmd))
    if not cur_host or cur_host.lower() != want_host:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s hostName (%s) does not match vCenter name %s - DNS domain not changed. Run on the host: %s"
                % (esxi.name, cur_host or "empty", vc_name, cmd))
    if cur_domain and cur_domain.lower() != want_domain:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s domainName (%s) does not match vCenter name %s - DNS domain not changed. Run on the host: %s"
                % (esxi.name, cur_domain, vc_name, cmd))
    if check_mode:
        return esxi, False, "would set DNS domain on %s: %s" % (esxi.name, want_domain)
    net_sys = _safe_attr(esxi, "configManager", "networkSystem")
    if net_sys is None:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s has no HostNetworkSystem - DNS domain not changed. Run on the host: %s"
                % (esxi.name, cmd))
    spec = vim.host.DnsConfig(
        dhcp=False,
        hostName=want_host,
        domainName=want_domain,
        address=list(_safe_attr(dns, "address", default=[]) or []),
        searchDomain=list(_safe_attr(dns, "searchDomain", default=[]) or []),
    )
    vnic = _safe_attr(dns, "virtualNicDevice", default=None)
    if vnic:
        spec.virtualNicDevice = vnic
    vnic6 = _safe_attr(dns, "ipv6VirtualNicDevice", default=None)
    if vnic6:
        spec.ipv6VirtualNicDevice = vnic6
    try:
        try:
            net_sys.UpdateDnsConfig(config=spec)
        except vim.fault.HostInDomain:
            cli = esxcli(si, address, port, validate_certs, timeout)
            cli.run(esxi._moId, "system.hostname.set", [("fqdn", vc_name.lower())])
    except Exception as e:                      # noqa: BLE001
        return (esxi, False,
                "INFO SA-VMCERT-24: could not set DNS domain on %s (%s). Run on the host: %s"
                % (esxi.name, fault_text(e), cmd))
    esxi = find_host(content, esxi.name)
    _, after_host, after_domain, _ = _esxi_dns(esxi)
    if after_host != want_host or after_domain.lower() != want_domain:
        return (esxi, False,
                "INFO SA-VMCERT-24: %s DNS domain did not update after the change (hostName=%s, domainName=%s). Run on the host: %s"
                % (esxi.name, after_host or "empty", after_domain or "empty", cmd))
    return esxi, True, "set DNS domain on %s: %s" % (esxi.name, want_domain)


def _esxi_required_sans(host, kinds):
    network = host.config.network
    hostname = host.name.rstrip(".")
    if "." not in hostname or _ip(hostname):
        _, label, domain, _ = _esxi_dns(host)
        if label:
            hostname = ".".join([label, domain]) if domain and "." not in label else label
    addresses = []
    if "ip" in kinds:
        manager = getattr(host.configManager, "virtualNicManager", None)
        mgmt = manager.QueryNetConfig(nicType="management") if manager else None
        selected = set(_safe_attr(mgmt, "selectedVnic", default=[]))
        vnics = _safe_attr(network, "vnic", default=[])
        if selected:
            vnics = [nic for nic in (_safe_attr(mgmt, "candidateVnic", default=[]) or vnics)
                     if nic.key in selected or nic.device in selected]
        else:
            vnics = [nic for nic in vnics if nic.device == "vmk0"]
        for nic in vnics:
            ip = _safe_attr(nic, "spec", "ip")
            addresses.append(_safe_attr(ip, "ipAddress"))
            addresses.extend(addr.ipAddress for addr in _safe_attr(ip, "ipV6Config", "ipV6Address", default=[]))
    return _required_sans(host.name, hostname, addresses, kinds)
