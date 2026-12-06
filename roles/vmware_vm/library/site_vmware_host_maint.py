#!/usr/bin/python
"""Resolve the whole request across vCenters before entering or exiting maintenance."""
import os
import sys
from contextlib import ExitStack

from ansible.module_utils.basic import AnsibleModule
try:
    from ansible.module_utils import site_vcenters as vc
    from ansible.module_utils import site_vmware_maint as maint
    from ansible.module_utils.site_host_maint_errors import coded
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "module_utils"))
    import site_vcenters as vc
    import site_vmware_maint as maint
    from site_host_maint_errors import coded


CODES = dict(host="SA-HOSTMM-03", evacuate="SA-HOSTMM-04", enter="SA-HOSTMM-05", exit="SA-HOSTMM-07")
RESULT = {"already in": "unchanged", "not in maintenance": "unchanged", "entered": "done", "exited": "done",
          "would enter": "would", "would exit": "would", "failed": "failed"}


class Refused(ValueError):
    pass


def inventory(stack, p, once=None):
    hosts, clusters, contents = [], [], {}
    once = vc.ReadOnce() if once is None else once
    centers = vc.vcenter_list(p["vcenters"])
    if not vc.HAS_PYVMOMI:
        raise RuntimeError("pyVmomi is missing in the execution environment")
    if not centers or not all(os.environ.get(k) for k in ("VMWARE_USER", "VMWARE_PASSWORD")):
        raise RuntimeError(vc.NO_VCENTER)
    for center in centers:
        si = vc.connect(center, p["validate_certs"], p["conn_timeout"])
        stack.callback(vc.disconnect, si)
        content = si.RetrieveContent()
        if once.seen(center, content):          # a second name of a vCenter already read: its hosts once
            continue
        contents[center] = content
        view = content.viewManager.CreateContainerView(content.rootFolder, [vc.vim.HostSystem, vc.vim.ClusterComputeResource], True)
        try:
            for obj in view.view:
                target = hosts if isinstance(obj, vc.vim.HostSystem) else clusters
                target.append((center, obj))
        finally:
            view.Destroy()
    return hosts, clusters, contents


def resolve(name, hosts):
    exact = [(vcname, h) for vcname, h in hosts if h.name.casefold() == name.casefold()]
    choices = exact or [(vcname, h) for vcname, h in hosts if h.name.split(".", 1)[0].casefold() == name.casefold()]
    return choices[0] if len(choices) == 1 else ("", None)


def state(name, center, host):
    return dict(host=name, vcenter=center, cluster=getattr(host.parent, "name", "") if host else "",
                in_maintenance=bool(host.runtime.inMaintenanceMode) if host else None,
                connection=str(host.runtime.connectionState) if host else "",
                running_vms=len(maint.host_running_vms(host)) if host else None)


def denied(privileged, action, center, h):
    """True when host h would change state and the session's maintenance privilege on it is not verified."""
    if privileged is None or h is None or bool(h.runtime.inMaintenanceMode) == (action == "enter"):
        return False
    try:
        return not privileged(center, h)
    except Exception:                                    # noqa: BLE001 - not verified counts as missing
        return True


def no_privilege(name):
    return coded("SA-HOSTMM-09", "maintenance privilege could not be verified on %s" % name)


def perform(hosts, clusters, names, cluster, action, vsan_mode, timeout, dry, expected_members=None, privileged=None):
    """privileged(center, host): the session holds Host.Config.Maintenance there. Checked in dry runs too."""
    if cluster:
        matches = [(center, c) for center, c in clusters if c.name == cluster]
        if len(matches) != 1:
            raise Refused(coded("SA-HOSTMM-02", "cluster %s matched %d clusters" % (cluster, len(matches))))
        center, selected = matches[0]
        members = sorted(selected.host, key=lambda h: h.name.casefold())
        member_names = [h.name for h in members]
        if action == "list":
            return [dict(state(h.name, center, h), result="unchanged", detail="listed", code="") for h in members]
        if expected_members is not None and member_names != expected_members:
            raise Refused(coded("SA-HOSTMM-02", "cluster membership changed after the audit"))
        if expected_members is None:
            seen = {n.casefold() for n in names}
            names = names + [n for n in member_names if n.casefold() not in seen]
    elif action == "list":
        raise Refused(coded("SA-HOSTMM-01", "list requires a cluster"))

    targets = [(name, *resolve(name, hosts)) for name in names]
    if action == "enter":
        # Scope managed-object identities to their vCenter. Different sessions can reuse the same IDs.
        requested = [(center, h) for _, center, h in targets if h is not None]
        for center, c in clusters:
            peers = list(c.host)
            if any((center, h) in requested for h in peers) and not any(
                    (center, h) not in requested and str(h.runtime.connectionState) == "connected"
                    and not h.runtime.inMaintenanceMode for h in peers):
                raise Refused(coded("SA-HOSTMM-06", "no connected host would remain outside maintenance in %s" % c.name))

    rows, stopped, stop_code = [], "", ""
    unknown = [name for name, _, h in targets if h is None]
    if action == "enter" and unknown:
        # a name vCenter does not know (a typo): no host enters, not even the ones before it
        stopped, stop_code = unknown[0], "SA-HOSTMM-02"
    refused = [name for name, center, h in targets if denied(privileged, action, center, h)]
    if action == "enter" and refused and not stopped:
        # preflight: a host the account may not put in maintenance stops every entry, in a dry run too
        stopped, stop_code = refused[0], "SA-HOSTMM-09"
    for name, center, h in targets:
        row = dict(host=name, vcenter=center, cluster="", in_maintenance=None, connection="", running_vms=None)
        if stopped and h is None:
            row.update(result="failed", code="SA-HOSTMM-02", detail=coded("SA-HOSTMM-02", "no unique host named %s" % name))
            rows.append(row)
            continue
        if stopped and stop_code == "SA-HOSTMM-09" and name in refused:
            row.update(state(name, center, h), result="failed", code="SA-HOSTMM-09", detail=no_privilege(h.name))
            rows.append(row)
            continue
        if stopped:
            why = ("not tried: %s is not a unique host in vCenter" % stopped if stop_code == "SA-HOSTMM-02" and stopped in unknown
                   else "not tried: the maintenance privilege is not verified on %s" % stopped if stop_code == "SA-HOSTMM-09"
                   else "not tried: stopped after %s failed" % stopped)
            row.update(result="failed", code=stop_code, detail=coded(stop_code, why))
            rows.append(row)
            continue
        try:
            row.update(state(name, center, h))
            if h is None:
                code = "SA-HOSTMM-02"
                row.update(result="failed", code=code, detail=coded(code, "no unique host named %s" % name))
            elif name in refused:
                row.update(result="failed", code="SA-HOSTMM-09", detail=no_privilege(h.name))
            else:
                options = dict(timeout=timeout, check_mode=dry, codes=CODES, coded=coded)
                outcome = (maint.enter_maintenance_one(h, vsan_mode, **options) if action == "enter"
                           else maint.exit_maintenance_one(h, **options))
                row.update(result=RESULT[outcome["status"]], detail=outcome["detail"], code=outcome["code"])
                if row["result"] == "done":
                    row["in_maintenance"] = action == "enter"
        except Exception as exc:
            code = "SA-HOSTMM-08"
            row.update(result="failed", code=code, detail=coded(code, maint.fault_text(exc)))
        if action == "enter" and row["result"] == "failed" and not stopped:
            stopped, stop_code = name, row["code"]
        rows.append(row)
    return rows


def main():
    module = AnsibleModule(argument_spec=dict(
        hosts=dict(type="list", elements="str", default=[]), cluster=dict(default=""),
        expected_members=dict(type="list", elements="str"), action=dict(choices=["list", "enter", "exit"], required=True),
        vsan_mode=dict(choices=["ensureObjectAccessibility", "evacuateAllData", "noAction"], default="ensureObjectAccessibility"),
        timeout=dict(type="int", default=1800), conn_timeout=dict(type="int", default=30),
        validate_certs=dict(type="bool", default=True), vcenters=dict(type="list", elements="str", default=[]),
        check=dict(type="bool", default=True)), supports_check_mode=True)
    p = module.params
    once = vc.ReadOnce()
    try:
        with ExitStack() as stack:
            hosts, clusters, contents = inventory(stack, p, once)
            results = perform(hosts, clusters, p["hosts"], p["cluster"], p["action"], p["vsan_mode"], p["timeout"],
                              module.check_mode or p["check"], p["expected_members"],
                              privileged=lambda center, h: maint.maintenance_privilege(contents[center], h))
    except Refused as exc:
        module.fail_json(msg=str(exc))
    except Exception as exc:
        detail = coded("SA-HOSTMM-08", maint.fault_text(exc))
        if p["action"] == "list":
            module.fail_json(msg=detail)
        results = [dict(host=h, vcenter="", cluster="", in_maintenance=None, connection="", running_vms=None,
                        result="failed", code="SA-HOSTMM-08", detail=detail) for h in p["hosts"]]
    rows = [dict(host=r["host"], node=("maintenance" if r["in_maintenance"] else r["connection"]) or "unknown",
                 result=r["result"], why=r["detail"], code=r["code"]) for r in results]
    module.exit_json(changed=any(r["result"] == "done" for r in rows), hosts=results, rows=rows, info=once.info)


if __name__ == "__main__":
    main()
