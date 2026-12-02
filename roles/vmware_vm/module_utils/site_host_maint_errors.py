"""Operator guidance for VMware host maintenance."""
ERROR_CODES = {
    "SA-HOSTMM-01": "Supply a reason, valid options and hosts within the limit.",
    "SA-HOSTMM-02": "Check the inventory name and use a unique host or cluster.",
    "SA-HOSTMM-03": "Reconnect the host in vCenter.",
    "SA-HOSTMM-04": "Move running VMs safely or restore fully automated DRS and peer capacity.",
    "SA-HOSTMM-05": "Inspect the maintenance task and host state before retrying.",
    "SA-HOSTMM-06": "Leave a connected host outside maintenance in each selected cluster.",
    "SA-HOSTMM-07": "Restore host health and inspect the exit task in vCenter.",
    "SA-HOSTMM-08": "Check the VMware vCenter credential, connectivity and inventory access.",
    "SA-HOSTMM-09": "Grant the vCenter account Host > Maintenance (Host.Config.Maintenance) on the host.",
}


def coded(code, detail):
    return "%s: %s. Fix: %s" % (code, " ".join(str(detail).split()).rstrip("."), ERROR_CODES[code])
