# -*- coding: utf-8 -*-
"""Pure validation, sizing, restore and artifact-parsing logic for VM resize (1.208.0).

Standard library only. All portal refusal codes are SA-RESIZE-40..59 (one line each:
what happened + fix). Job-side codes SA-RESIZE-01..39 are mapped to short fixes for
the job result table.

Everything parsed from AAP artifacts or job logs is treated as untrusted input:
shapes and types are checked strictly, counts and lengths are capped, and malformed
lines are skipped without raising.
"""
from __future__ import absolute_import, division, print_function

import datetime as dt
import fnmatch
import json
import math
import re
import unicodedata
import uuid
from urllib.parse import parse_qs, unquote

try:
    import ops_rightsize
except ImportError:
    ops_rightsize = None

try:
    import site_portal_filters as _spf
except ImportError:
    _spf = None

ACTION_KEY = "vm_resize"
DEFAULT_WORKFLOW = "VM - resize (approved)"
CHECK_PLAYBOOK = "playbooks/vm_resize_check.yml"
APPLY_PLAYBOOK = "playbooks/vm_resize_apply.yml"
DONE = ("successful", "failed", "error", "canceled")

MAX_VMS = 10
MAX_IDS_QUERY = 50
MAX_QUERY_LEN = 4096
MAX_ID_LEN = 256
STALE_HOURS = 36
REASON_MIN = 5
REASON_MAX = 200
REQUEST_MAX_LEN = 20000
MAX_OPTIONS = 12
RESULT_LOG_PREFIX = "SA-RESIZE-RESULT "
MAX_LOG_LINE_LEN = 4096
MAX_PLAN_VMS = 20
MAX_REFUSED_VMS = 50
MAX_LOG_RESULTS = 20
MAX_WARNINGS = 20
MAX_PARTNER_GROUPS = 200

OUTCOMES = ("changed", "unchanged", "skipped", "put_back", "failed", "not_attempted")
MODES = ("live", "shutdown", "offline")

_UUID_RE = re.compile(r"^[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}$")
_JOB_ID_RE = re.compile(r"^[1-9][0-9]{0,17}$")
_BRACE_RE = re.compile(r"\{[\s]*[\{%#]|[%#\}][\s]*\}")
_APPLIANCE_RE = re.compile(r"vcls-|vcenter|vcsa|vpxd|vmware.*appliance|eam-agent", re.I)

CODE_TEXT = {
    "SA-RESIZE-40": "Start VM resizes from VI & NetApp > Right-sizing. Generic and direct launches are blocked.",
    "SA-RESIZE-41": "You do not have Run permission for VM - resize (approved). Ask a portal admin to grant Run access.",
    "SA-RESIZE-42": "VM resize or the report database is not configured here. Check portal setup and attach the Report database credential.",
    "SA-RESIZE-43": "Invalid request format, key, or value type. Reload Right-sizing and submit a fresh selection.",
    "SA-RESIZE-44": "Reason must be 5 to 200 plain characters with no control characters or template braces.",
    "SA-RESIZE-45": "Select between 1 and 10 VMs per resize request.",
    "SA-RESIZE-46": "The same VM was listed more than once. Remove duplicate selections and try again.",
    "SA-RESIZE-47": "Unknown VM or missing valid vCenter/VM/run identifier. Refresh Right-sizing and rerun the full report.",
    "SA-RESIZE-48": "This VM is hidden or ignored on VI & NetApp. Bring it back in Hidden and ignored before requesting a resize.",
    "SA-RESIZE-49": "This VM is protected, excluded, or a management appliance. Leave it out of the request.",
    "SA-RESIZE-50": "This VM's right-sizing lane or flags do not allow a resize here. Only Give back and Add rows without limits or memory taken back are eligible.",
    "SA-RESIZE-51": "This right-sizing result is older than 36 hours (or from the future). Run the full VM - right-sizing report first.",
    "SA-RESIZE-52": "This VM's vCenter is not in the portal's allowed vCenters. Check vCenter configuration.",
    "SA-RESIZE-53": "Two cluster partners cannot be resized in the same run. Leave one partner off and request it separately.",
    "SA-RESIZE-54": "Target size is not allowed. Keep the suggested direction, stay within half to double, meet guest minimums, and change memory in whole GB.",
    "SA-RESIZE-55": "Restore job was not found or you do not have access to view it.",
    "SA-RESIZE-56": "Restore job is not a completed apply step of workflow VM - resize (approved).",
    "SA-RESIZE-57": "This apply job has no saved vm_resize_result (cancelled, killed, or still running). Put the old size back is unavailable.",
    "SA-RESIZE-58": "A restore run cannot itself be restored. Use the original resize apply job instead.",
    "SA-RESIZE-59": "No changed VM from that apply job matches the request to put back.",
}

JOB_CODE_FIX = {
    "SA-RESIZE-01": "Use a fresh selection, a plain 5-200 character reason, and positive timeouts.",
    "SA-RESIZE-02": "Select 1-10 VMs within vm_resize_max.",
    "SA-RESIZE-03": "Check the original apply job, VM inventory ID, and current size.",
    "SA-RESIZE-04": "Check clocks and rerun the full VM - right-sizing report.",
    "SA-RESIZE-05": "Review history, guest state, and limits on the Right-sizing tab.",
    "SA-RESIZE-06": "Refresh Right-sizing so it reflects the current VM size.",
    "SA-RESIZE-07": "Check guest minimums and use whole GB for memory changes.",
    "SA-RESIZE-08": "Follow the suggestion direction within half to double the current size.",
    "SA-RESIZE-09": "Leave protected VMs and management appliances out.",
    "SA-RESIZE-10": "Correct partner groups and submit one partner at a time.",
    "SA-RESIZE-11": "Resolve the template, connectivity, task, or question in vCenter.",
    "SA-RESIZE-12": "Fault tolerance is configured; review this VM by hand.",
    "SA-RESIZE-13": "Choose a CPU count that is a multiple of cores per socket.",
    "SA-RESIZE-14": "CPU reservation or finite MHz limit is set; check by hand.",
    "SA-RESIZE-15": "Memory reservation, lock, or limit conflicts with the new size; check resource settings.",
    "SA-RESIZE-16": "Review manual NUMA settings before resizing.",
    "SA-RESIZE-17": "Launch workflow VM - resize (approved) with matching organization and job ID.",
    "SA-RESIZE-18": "Check AAP API access, CA trust, and job retention.",
    "SA-RESIZE-19": "Approval was denied, missing, or expired; request again.",
    "SA-RESIZE-20": "Remove reserved resize variables and start a fresh workflow.",
    "SA-RESIZE-21": "Check the VMware credential, vCenter endpoints, and tasks.",
    "SA-RESIZE-22": "Verify the vm_rightsize_result table and reader grants.",
    "SA-RESIZE-23": "Verify both UUIDs and the VM inventory ID.",
    "SA-RESIZE-24": "Check host capacity, maintenance mode, and guest limits.",
    "SA-RESIZE-25": "Check VMware role privileges on this VM.",
    "SA-RESIZE-26": "Review the VM and request a fresh plan.",
    "SA-RESIZE-27": "Check vCenter login, active tasks, size, and power state.",
    "SA-RESIZE-28": "Verify recovery and power state in vCenter before retrying.",
    "SA-RESIZE-29": "Wait for the active vCenter task to finish before retrying.",
    "SA-RESIZE-30": "Inspect the failed task ID and fault in vCenter.",
    "SA-RESIZE-31": "Start VMware Tools before retrying.",
    "SA-RESIZE-32": "Check VMware Tools and guest logs for shutdown refusal.",
    "SA-RESIZE-33": "Check power state; if the guest powers off later, start it by hand.",
    "SA-RESIZE-34": "Compare the VM console, power state, and job result.",
    "SA-RESIZE-35": "Check admission, host capacity, and power state.",
    "SA-RESIZE-36": "Old size recovery was attempted; verify final size, power, and capacity.",
    "SA-RESIZE-37": "VM is on at the reported size, but Tools did not answer; check the console and Tools service.",
    "SA-RESIZE-38": "Resolve the earlier VM failure and resubmit untouched VMs.",
    "SA-RESIZE-39": "Fix the listed refusal causes before requesting again.",
}


def error_body(code, detail=""):
    base = CODE_TEXT.get(code, "Resize request refused.")
    msg = "%s: %s" % (code, detail or base)
    return {"code": code, "error": msg}


def is_int_strict(v):
    return type(v) is int


def is_valid_uuid(v):
    if not isinstance(v, str) or not _UUID_RE.fullmatch(v):
        return False
    try:
        return uuid.UUID(v).int != 0
    except ValueError:
        return False


def is_valid_job_id(v):
    if isinstance(v, bool):
        return False
    if type(v) is int:
        return 0 < v < 10 ** 18
    return isinstance(v, str) and bool(_JOB_ID_RE.fullmatch(v))


def _has_control(text):
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _has_braces(text):
    if _spf is not None and hasattr(_spf, "templating"):
        if _spf.templating(text):
            return True
    norm = unicodedata.normalize("NFKC", text)
    norm = "".join(ch for ch in norm if unicodedata.category(ch) != "Cf")
    return bool(_BRACE_RE.search(norm))


def _clean_text(value, limit=240):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
    return " ".join(text.split())[:limit]


def check_reason(value):
    """Return (cleaned_reason, None) or (None, (code, why))."""
    if not isinstance(value, str):
        return None, ("SA-RESIZE-44", CODE_TEXT["SA-RESIZE-44"])
    if len(value) > REASON_MAX or len(value.strip()) < REASON_MIN:
        return None, ("SA-RESIZE-44", CODE_TEXT["SA-RESIZE-44"])
    if _has_control(value) or not value.isprintable():
        return None, ("SA-RESIZE-44", CODE_TEXT["SA-RESIZE-44"])
    if _has_braces(value):
        return None, ("SA-RESIZE-44", CODE_TEXT["SA-RESIZE-44"])
    return value.strip(), None


def _strict_json_loads(text):
    def _unique(pairs):
        out = {}
        for k, v in pairs:
            if not isinstance(k, str) or k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out

    return json.loads(text, object_pairs_hook=_unique)


def is_resize_action(action, workflow_name=DEFAULT_WORKFLOW):
    """True when an action entry targets VM resize workflow or either resize playbook."""
    if not isinstance(action, dict):
        return False
    if action.get("name") == ACTION_KEY:
        return True
    pb = str(action.get("playbook") or "").replace("\\", "/").lstrip("./")
    if pb in (CHECK_PLAYBOOK, APPLY_PLAYBOOK) or pb.endswith("/" + CHECK_PLAYBOOK) or pb.endswith("/" + APPLY_PLAYBOOK):
        return True
    aap = action.get("aap") or {}
    if isinstance(aap, dict) and aap.get("type") == "workflow":
        name = str(aap.get("name") or "").strip()
        if name and workflow_name and name == workflow_name:
            return True
    return False


def parse_json_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            v = json.loads(s)
            return v if isinstance(v, list) else []
        except ValueError:
            return []
    return []


def _parse_partner_groups(raw):
    items = parse_json_list(raw)
    out = []
    for g in items[:MAX_PARTNER_GROUPS]:
        if isinstance(g, list):
            cleaned = [str(x).strip() for x in g if isinstance(x, str) and x.strip()]
            if len(cleaned) >= 2:
                out.append(cleaned)
    return out


def _parse_str_list(raw):
    items = parse_json_list(raw)
    return [str(x).strip() for x in items if isinstance(x, str) and x.strip()]


def policy_from_env(env, wall_exclude_vms=()):
    """Build normalized resize policy dict from portal environment variables."""
    def _int_clamped(key, default, lo, hi):
        raw = str(env.get(key, default) or default).strip()
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = default
        return max(lo, min(hi, val))

    def _float_clamped(key, default, lo, hi):
        raw = str(env.get(key, default) or default).strip()
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = default
        if not math.isfinite(val):
            val = default
        return max(lo, min(hi, val))

    wf = str(env.get("PORTAL_VM_RESIZE_WORKFLOW", DEFAULT_WORKFLOW) or DEFAULT_WORKFLOW).strip() or DEFAULT_WORKFLOW
    exclude = _parse_str_list(env.get("PORTAL_VM_RIGHTSIZE_EXCLUDE"))
    for pat in wall_exclude_vms or ():
        s = str(pat or "").strip()
        if s and s not in exclude:
            exclude.append(s)
    return {
        "max_vms": _int_clamped("PORTAL_VM_RESIZE_MAX", MAX_VMS, 1, MAX_VMS),
        "min_vcpus": _int_clamped("PORTAL_VM_RIGHTSIZE_MIN_VCPUS", 2, 1, 1024),
        "min_vcpus_windows": _int_clamped("PORTAL_VM_RIGHTSIZE_MIN_VCPUS_WINDOWS", 2, 1, 1024),
        "min_mem_gb": _float_clamped("PORTAL_VM_RIGHTSIZE_MIN_MEM_GB", 2.0, 2.0, 16384.0),
        "min_mem_gb_windows": _float_clamped("PORTAL_VM_RIGHTSIZE_MIN_MEM_GB_WINDOWS", 4.0, 2.0, 16384.0),
        "protected": _parse_str_list(env.get("PORTAL_VM_PROTECTED")),
        "exclude": exclude,
        "partner_groups": _parse_partner_groups(env.get("PORTAL_VM_RESIZE_PARTNER_GROUPS")),
        "workflow_name": wf,
        # 1.208.0: off by default; the portal refuses resize requests (RESIZE-OFF) until an admin turns it on
        "enabled": str(env.get("PORTAL_VM_RESIZE_ENABLED", "0") or "0").strip().lower() in ("1", "true", "yes", "on"),
    }


def policy_from_cfg(cfg):
    pol = getattr(cfg, "vm_resize_policy", None)
    if isinstance(pol, dict):
        return pol
    return policy_from_env({})


def parse_query(query_str):
    """Strictly parse GET /api/ops/resize query string.

    Returns ("ids", [id, ...], None), ("restore", int_job_id, None), or (None, None, (status, body)).
    """
    qs = str(query_str or "")
    if not qs:
        return None, None, (400, error_body("SA-RESIZE-43", "Provide either ids=... or restore=<job id>."))
    if len(qs) > MAX_QUERY_LEN or _has_control(qs):
        return None, None, (400, error_body("SA-RESIZE-43", "Invalid query string."))
    try:
        parsed = parse_qs(qs, keep_blank_values=True, max_num_fields=4)
    except ValueError:
        return None, None, (400, error_body("SA-RESIZE-43", "Too many query parameters."))
    keys = list(parsed.keys())
    if keys == ["ids"] and len(parsed["ids"]) == 1:
        raw = parsed["ids"][0]
        if _has_control(raw):
            return None, None, (400, error_body("SA-RESIZE-43", "Control character in VM ids."))
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        if not parts:
            return None, None, (400, error_body("SA-RESIZE-45", "Select at least 1 VM."))
        if len(parts) > MAX_IDS_QUERY:
            return None, None, (400, error_body("SA-RESIZE-45", "At most %d VM ids may be queried at once." % MAX_IDS_QUERY))
        out = []
        seen = set()
        for p in parts:
            if len(p) > MAX_ID_LEN:
                return None, None, (400, error_body("SA-RESIZE-43", "VM id is too long."))
            k = p.casefold()
            if k in seen:
                continue
            seen.add(k)
            out.append(p)
        return "ids", out, None
    if keys == ["restore"] and len(parsed["restore"]) == 1:
        raw = parsed["restore"][0].strip()
        if not is_valid_job_id(raw) or not _JOB_ID_RE.fullmatch(raw):
            return None, None, (400, error_body("SA-RESIZE-43", "Invalid restore job id."))
        return "restore", int(raw), None
    return None, None, (400, error_body("SA-RESIZE-43", "Use only ids=... or restore=<job id> (each once)."))


def _thin_options(values, keep, limit=MAX_OPTIONS):
    """Keep sorted unique values capped at limit, always retaining items in keep."""
    uniq = sorted(set(values))
    if len(uniq) <= limit:
        return uniq
    must = sorted(set(v for v in keep if v in uniq))
    pool = [v for v in uniq if v not in must]
    slots = max(0, limit - len(must))
    picked = list(must)
    if slots and pool:
        if len(pool) <= slots:
            picked.extend(pool)
        elif slots == 1:
            picked.append(pool[0])
        else:
            last = len(pool) - 1
            for i in range(slots):
                idx = int(round(i * last / float(slots - 1)))
                picked.append(pool[idx])
    return sorted(set(picked))[:limit]


def _rec_mem_mb(val_gb):
    """Convert report mem_gb number to integer MB cleanly."""
    try:
        f = float(val_gb)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(f) or f <= 0:
        return 0
    return int(round(f * 1024))


def cpu_options(now_cpu, sug_cpu, held_cpu=None, min_vcpus=2):
    """Offer even counts plus the current and suggested sizes. The job checks socket layout."""
    if not is_int_strict(now_cpu) or now_cpu <= 0:
        return []
    if held_cpu is not None or not is_int_strict(sug_cpu) or sug_cpu == now_cpu:
        return [now_cpu]
    floor = max(1, int(min_vcpus))
    if sug_cpu < now_cpu:
        lo = max(1, floor, (now_cpu + 1) // 2)
        candidates = [v for v in range(lo, now_cpu) if v % 2 == 0 or v == sug_cpu]
        candidates.append(now_cpu)
        keep = [now_cpu]
        if sug_cpu in candidates:
            keep.append(sug_cpu)
        if lo in candidates:
            keep.append(lo)
        return _thin_options(candidates, keep, MAX_OPTIONS)
    # Growth
    hi = now_cpu * 2
    candidates = [now_cpu] + [v for v in range(max(floor, now_cpu + 1), hi + 1) if v % 2 == 0 or v == sug_cpu]
    keep = [now_cpu]
    if sug_cpu in candidates:
        keep.append(sug_cpu)
    if hi in candidates:
        keep.append(hi)
    return _thin_options(candidates, keep, MAX_OPTIONS)


def mem_options_mb(now_mb, sug_mb, held_gb=None, min_mem_gb=2.0):
    """Return legal memory choices in MB (whole-GB changes, at most 12), always containing now_mb and legal sug_mb."""
    if not is_int_strict(now_mb) or now_mb < 2048:
        return []
    if held_gb is not None or not is_int_strict(sug_mb) or sug_mb == now_mb:
        return [now_mb]
    floor_mb = max(2048, int(math.ceil(float(min_mem_gb) * 1024.0)))
    # Whole-GB floor ceiling
    floor_gb = max(2, int(math.ceil(floor_mb / 1024.0)))
    if sug_mb < now_mb:
        lo_mb = max(2048, (now_mb + 1) // 2)
        lo_gb = max(floor_gb, (lo_mb + 1023) // 1024)
        hi_gb = (now_mb - 1) // 1024
        candidates = [g * 1024 for g in range(lo_gb, hi_gb + 1) if lo_mb <= g * 1024 < now_mb and g * 1024 >= floor_mb]
        candidates.append(now_mb)
        keep = [now_mb]
        if sug_mb in candidates:
            keep.append(sug_mb)
        if candidates and candidates[0] != now_mb:
            keep.append(candidates[0])
        return _thin_options(candidates, keep, MAX_OPTIONS)
    # Growth
    hi_mb = now_mb * 2
    lo_gb = max(floor_gb, (now_mb // 1024) + 1)
    hi_gb = hi_mb // 1024
    candidates = [now_mb] + [g * 1024 for g in range(lo_gb, hi_gb + 1) if now_mb < g * 1024 <= hi_mb and g * 1024 >= floor_mb]
    keep = [now_mb]
    if sug_mb in candidates:
        keep.append(sug_mb)
    if candidates and candidates[-1] != now_mb:
        keep.append(candidates[-1])
    return _thin_options(candidates, keep, MAX_OPTIONS)


def _is_windows(rec):
    guest = str(rec.get("guest_os") or "").strip().lower()
    return bool(rec.get("windows")) or guest.startswith("win") or "windows" in guest


def _rec_floors(rec, policy):
    if _is_windows(rec):
        return int(policy.get("min_vcpus_windows", 2)), float(policy.get("min_mem_gb_windows", 4.0))
    return int(policy.get("min_vcpus", 2)), float(policy.get("min_mem_gb", 2.0))


def validate_target_size(rec, new_cpu, new_memory_mb, policy):
    """Mirror site_vm_resize.targets() Rule H validation for a non-restore request.

    Returns (True, "") or (False, why_text).
    """
    if not is_int_strict(new_cpu) or not is_int_strict(new_memory_mb):
        return False, "CPU and memory must be whole numbers."
    old_cpu = int(rec.get("cpus_now") or 0)
    old_mem = _rec_mem_mb(rec.get("mem_gb_now"))
    sug_cpu = int(rec.get("cpus_suggested") or old_cpu)
    sug_mem = _rec_mem_mb(rec.get("mem_gb_suggested"))
    held_cpu = rec.get("cpus_held")
    held_mem = rec.get("mem_gb_held")

    if new_cpu < 1 or new_memory_mb < 2048 or new_memory_mb % 4 != 0 or new_cpu >= 2 ** 31 or new_memory_mb >= 2 ** 31:
        return False, "Size must be at least 1 vCPU and 2 GB (multiple of 4 MB)."
    if (new_cpu, new_memory_mb) == (old_cpu, old_mem):
        return False, "Choose a different CPU or memory size."
    min_cpu, min_mem_gb = _rec_floors(rec, policy)
    if new_cpu != old_cpu and new_cpu < min_cpu:
        return False, "CPU cannot go below the floor of %d vCPU." % min_cpu
    if new_cpu % 2 and new_cpu not in (old_cpu, sug_cpu):
        return False, "Choose an even vCPU count, the current count or the suggestion."
    if new_memory_mb != old_mem:
        if new_memory_mb < 1024 * min_mem_gb:
            return False, "Memory cannot go below the floor of %s GB." % _fmt_gb_num(min_mem_gb)
        if new_memory_mb % 1024 != 0:
            return False, "Change memory in whole GB steps."
    for label, old, wanted, suggested, held in (
        ("CPU", old_cpu, new_cpu, sug_cpu, held_cpu),
        ("Memory", old_mem, new_memory_mb, sug_mem, held_mem),
    ):
        if wanted == old:
            continue
        if held is not None:
            return False, "%s change is held by Aria Operations." % label
        if (wanted - old) * (suggested - old) <= 0:
            return False, "%s must stay in the recommended direction." % label
        if not (old <= 2 * wanted and wanted <= 2 * old):
            return False, "%s can only be cut to half or grown to double in one run." % label
    return True, ""


def _fmt_gb_num(val):
    f = float(val)
    if f == int(f):
        return "%d" % int(f)
    return ("%.1f" % f).rstrip("0").rstrip(".")


def _normalize_power(power):
    p = str(power or "").strip().lower()
    if p in ("poweredoff", "powered off", "off"):
        return "off"
    if p in ("poweredon", "powered on", "on", "tools degraded", "tools not responding", "heartbeat lost") or p.startswith("cpu stuck"):
        return "on"
    return "unknown"


def mode_preview(old_cpu, old_mem_mb, new_cpu, new_mem_mb, power, cpu_hot_add, mem_hot_add):
    """Return dict {kind, label, why} for UI mode chips.

    kind is one of: "live", "shutdown", "offline", "check".
    """
    p = _normalize_power(power)
    if p == "off":
        return {"kind": "offline", "label": "Off now", "why": "VM is off; it will be resized while off and left off."}
    if p == "unknown":
        return {"kind": "check", "label": "Checked by the job", "why": "Power state is not known here; the check job reads it live."}
    # Power is on
    if new_cpu < old_cpu or new_mem_mb < old_mem_mb:
        return {"kind": "shutdown", "label": "Needs a shutdown", "why": "Decreasing CPU or memory needs a clean guest shutdown."}
    grow_cpu = new_cpu > old_cpu
    grow_mem = new_mem_mb > old_mem_mb
    if not grow_cpu and not grow_mem:
        return {"kind": "check", "label": "Checked by the job", "why": "No size change selected."}
    if (grow_cpu and cpu_hot_add is None) or (grow_mem and mem_hot_add is None):
        return {"kind": "check", "label": "Checked by the job", "why": "Hot-add switch is not known here; the check job reads it live."}
    if grow_cpu and cpu_hot_add is False:
        return {"kind": "shutdown", "label": "Needs a shutdown", "why": "CPU hot-add is off; needs a clean guest shutdown."}
    if grow_mem and mem_hot_add is False:
        return {"kind": "shutdown", "label": "Needs a shutdown", "why": "Memory hot-add is off; needs a clean guest shutdown."}
    return {"kind": "live", "label": "Live", "why": "Hot-add appears on and the VM is running; the check job confirms OS support."}


def _ids_for_rec(rec):
    name = str(rec.get("name") or "").strip().lower().rstrip(".")
    out = set()
    if name:
        out.add(name)
        if not re.fullmatch(r"[0-9.]+", name):
            out.add(name.split(".", 1)[0])
    vm_uuid = str(rec.get("vm_uuid") or "").strip().lower()
    if vm_uuid:
        out.add(vm_uuid)
    return out


def is_protected_or_excluded(rec, policy):
    ids = _ids_for_rec(rec)
    patterns = list(policy.get("protected") or ()) + list(policy.get("exclude") or ())
    for pat in patterns:
        p = str(pat or "").strip().lower()
        if not p:
            continue
        if any(x == p or fnmatch.fnmatchcase(x, p) for x in ids):
            return True, "Matched protected or excluded list (%s)." % pat
    name = str(rec.get("name") or "")
    guest_os = str(rec.get("guest_os") or "")
    if _APPLIANCE_RE.search(name + " " + guest_os):
        return True, "Management appliance VMs cannot be resized here."
    return False, ""


def partner_group_indices(rec, partner_groups):
    ids = _ids_for_rec(rec)
    out = []
    for idx, group in enumerate(partner_groups or ()):
        members = {str(m).strip().lower().rstrip(".") for m in group if isinstance(m, str) and m.strip()}
        if ids.intersection(members):
            out.append(idx + 1)
    return out


def _rec_run_epoch(rec):
    ra = rec.get("run_at")
    if isinstance(ra, dt.datetime):
        if ra.tzinfo is not None:
            return ra.astimezone(dt.timezone.utc).timestamp()
        return ra.replace(tzinfo=dt.timezone.utc).timestamp()
    text = str(ra or "").strip()
    if text:
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = dt.datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return None
    return None


def _row_id(rec):
    return ("%s:%s" % (rec.get("vc_uuid") or "", rec.get("vm_key") or rec.get("vm_uuid") or rec.get("name") or "")).strip(":")


def _live_vm_info(rec, live_doc):
    if ops_rightsize is None or not isinstance(live_doc, dict):
        return {}
    _, vms_by_moref = ops_rightsize._live_index(live_doc)
    vc = str(rec.get("vcenter") or "")
    moref = str(rec.get("vm_moref") or "")
    return vms_by_moref.get((vc.lower(), moref), {})


def check_row_eligibility(rec, *, now_ts, hide_mode, policy, allowed_vcs_cf):
    """Evaluate a raw vm_rightsize_result row against portal rules.

    Returns (ok, code, why, notes, options_dict).
    """
    vc_uuid = str(rec.get("vc_uuid") or "").strip()
    vm_uuid = str(rec.get("vm_uuid") or "").strip()
    run_id = str(rec.get("run_id") or "").strip()
    if not (is_valid_uuid(vc_uuid) and is_valid_uuid(vm_uuid) and is_valid_uuid(run_id)):
        return False, "SA-RESIZE-47", CODE_TEXT["SA-RESIZE-47"], [], {}
    if allowed_vcs_cf is not None and vc_uuid.casefold() not in allowed_vcs_cf:
        return False, "SA-RESIZE-52", CODE_TEXT["SA-RESIZE-52"], [], {}
    if hide_mode in ("hide", "ignore"):
        return False, "SA-RESIZE-48", "VM is %s on VI & NetApp. Bring it back before requesting a resize." % hide_mode, [], {}
    prot, prot_why = is_protected_or_excluded(rec, policy)
    if prot:
        return False, "SA-RESIZE-49", prot_why, [], {}
    if rec.get("cpu_limit_mhz") is not None:
        try:
            limit = float(rec["cpu_limit_mhz"])
            if math.isfinite(limit) and limit >= 0:
                return False, "SA-RESIZE-50", "This VM has a CPU limit (%g MHz). Remove the limit before resizing." % limit, [], {}
        except (TypeError, ValueError, OverflowError):
            pass
    lane = str(rec.get("next_step") or rec.get("lane") or "none")
    if lane not in ("back", "add") or bool(rec.get("limited")) or bool(rec.get("taken_back")):
        return False, "SA-RESIZE-50", CODE_TEXT["SA-RESIZE-50"], [], {}
    run_epoch = _rec_run_epoch(rec)
    if run_epoch is None:
        return False, "SA-RESIZE-51", CODE_TEXT["SA-RESIZE-51"], [], {}
    age_s = now_ts - run_epoch
    if age_s < 0 or age_s > STALE_HOURS * 3600:
        return False, "SA-RESIZE-51", CODE_TEXT["SA-RESIZE-51"], [], {}

    old_cpu = int(rec.get("cpus_now") or 0)
    sug_cpu = int(rec.get("cpus_suggested") or old_cpu)
    old_mem_mb = _rec_mem_mb(rec.get("mem_gb_now"))
    if old_mem_mb < 2048:
        return False, "SA-RESIZE-50", "Current memory is below the 2 GB minimum for resizing.", [], {}
    sug_mem_mb = _rec_mem_mb(rec.get("mem_gb_suggested"))
    held_cpu = rec.get("cpus_held")
    held_gb = rec.get("mem_gb_held")
    min_cpu, min_mem_gb = _rec_floors(rec, policy)
    cpu_opts = cpu_options(old_cpu, sug_cpu, held_cpu, min_cpu)
    mem_opts = mem_options_mb(old_mem_mb, sug_mem_mb, held_gb, min_mem_gb)

    def_cpu = sug_cpu if sug_cpu in cpu_opts else old_cpu
    def_mem = sug_mem_mb if sug_mem_mb in mem_opts else old_mem_mb
    if (def_cpu, def_mem) == (old_cpu, old_mem_mb):
        # Try any legal changed option from the lists.
        alt_cpu = next((c for c in cpu_opts if c != old_cpu), old_cpu)
        alt_mem = next((m for m in mem_opts if m != old_mem_mb), old_mem_mb)
        def_cpu, def_mem = alt_cpu, alt_mem
    ok_def, _ = validate_target_size(rec, def_cpu, def_mem, policy)
    if not ok_def:
        # Still allow if some combination in options is valid.
        found = False
        for c in cpu_opts:
            for m in mem_opts:
                if validate_target_size(rec, c, m, policy)[0]:
                    def_cpu, def_mem = c, m
                    found = True
                    break
            if found:
                break
        if not found:
            return False, "SA-RESIZE-50", "No allowed size change fits guest minimums and limits for this VM.", [], {}

    notes = []
    if _is_windows(rec) and def_mem < old_mem_mb:
        notes.append("Windows memory cut: check application and database use before approving.")
    if rec.get("check_guest"):
        notes.append("Report advises checking inside the guest.")
    if held_cpu is not None or held_gb is not None:
        notes.append("Part of the suggestion is held by Aria Operations and locked.")
    options = {
        "cpu_options": cpu_opts,
        "mem_options_mb": mem_opts,
        "default_cpu": def_cpu,
        "default_mem_mb": def_mem,
        "old_cpu": old_cpu,
        "old_mem_mb": old_mem_mb,
        "sug_cpu": sug_cpu,
        "sug_mem_mb": sug_mem_mb,
    }
    return True, "", "", notes, options


def annotate_rightsize_doc(doc, policy, allowed_vcs_cf=None):
    """Add resize_block and resize_groups to each row of a RightsizeReader document."""
    if not isinstance(doc, dict) or doc.get("state") != "ok":
        return doc
    now_ts = float(doc.get("now") or dt.datetime.now(dt.timezone.utc).timestamp())
    pgroups = policy.get("partner_groups") or ()
    for vm in doc.get("vms") or ():
        # Convert ops_rightsize formatted row into raw-like dict for eligibility checks.
        cpu = vm.get("cpu") or {}
        mem = vm.get("mem") or {}
        raw = {
            "vc_uuid": vm.get("vc_uuid") or "",
            "vm_uuid": vm.get("vm_uuid") or "",
            "run_id": vm.get("run_id") or "",
            "name": vm.get("name") or "",
            "guest_os": vm.get("os") or "",
            "windows": bool(vm.get("windows")),
            "next_step": vm.get("lane") or "none",
            "limited": bool(vm.get("limited")),
            "taken_back": bool(vm.get("taken_back")),
            "run_at": vm.get("run_at") or "",
            "cpus_now": cpu.get("now") or 0,
            "cpus_suggested": cpu.get("sug") or cpu.get("now") or 0,
            "cpus_held": cpu.get("held"),
            "mem_gb_now": mem.get("now") or 0,
            "mem_gb_suggested": mem.get("sug") or mem.get("now") or 0,
            "mem_gb_held": mem.get("held"),
            "cpu_limit_mhz": vm.get("cpu_limit_mhz"),
            "check_guest": bool(vm.get("check_guest")),
        }
        hide_mode = "ignore" if vm.get("ignored") else ""
        # On the list view, run_id may not be present in older formatted rows; check uuid fields without failing solely on run_id.
        if not raw["run_id"] and is_valid_uuid(raw["vc_uuid"]) and is_valid_uuid(raw["vm_uuid"]):
            raw["run_id"] = "00000000-0000-4000-8000-000000000001"
        ok, code, why, _notes, _opts = check_row_eligibility(
            raw, now_ts=now_ts, hide_mode=hide_mode, policy=policy, allowed_vcs_cf=allowed_vcs_cf,
        )
        vm["resize_block"] = None if ok else {"code": code, "why": why}
        vm["resize_groups"] = partner_group_indices(raw, pgroups) if ok else []
    return doc


def _hot_add_value(rec, key):
    if key not in rec or rec[key] is None:
        return None
    return bool(rec[key])


def build_form_model(ids, *, read_raw_vm_fn, now_ts, hide_choices, live_doc, policy, allowed_vcs_cf, zone="Europe/Berlin"):
    """Build the GET /api/ops/resize?ids=... form model from fresh DB rows and live inventory."""
    tz = ops_rightsize._tz(zone) if ops_rightsize is not None else dt.timezone.utc
    today = dt.datetime.fromtimestamp(now_ts, tz).date().isoformat()
    pgroups = policy.get("partner_groups") or ()
    max_vms = int(policy.get("max_vms") or MAX_VMS)

    vms_out = []
    refused = []
    used_partners = {}  # group_idx -> vm_name

    for rid in ids:
        if ":" not in rid:
            refused.append({"id": rid, "name": rid, "size": "", "code": "SA-RESIZE-47", "why": CODE_TEXT["SA-RESIZE-47"]})
            continue
        vc_uuid, vm_key = rid.split(":", 1)
        if not is_valid_uuid(vc_uuid) or not vm_key:
            refused.append({"id": rid, "name": rid, "size": "", "code": "SA-RESIZE-47", "why": CODE_TEXT["SA-RESIZE-47"]})
            continue
        if allowed_vcs_cf is not None and vc_uuid.casefold() not in allowed_vcs_cf:
            refused.append({"id": rid, "name": rid, "size": "", "code": "SA-RESIZE-52", "why": CODE_TEXT["SA-RESIZE-52"]})
            continue
        rec = read_raw_vm_fn(vc_uuid, vm_key)
        if not isinstance(rec, dict):
            refused.append({"id": rid, "name": vm_key, "size": "", "code": "SA-RESIZE-47", "why": CODE_TEXT["SA-RESIZE-47"]})
            continue
        vm_info = _live_vm_info(rec, live_doc)
        hide_mode = ""
        if ops_rightsize is not None:
            hide_mode, _ = ops_rightsize._resolve_hide(rec, vm_info.get("vm_ref"), hide_choices, today)
        name = _clean_text(rec.get("name") or vm_key, 200)
        old_cpu = int(rec.get("cpus_now") or 0)
        old_mem_mb = _rec_mem_mb(rec.get("mem_gb_now"))
        size_txt = "%d vCPU · %s GB" % (old_cpu, _fmt_gb_num(old_mem_mb / 1024.0)) if old_cpu and old_mem_mb else ""
        ok, code, why, notes, opts = check_row_eligibility(
            rec, now_ts=now_ts, hide_mode=hide_mode, policy=policy, allowed_vcs_cf=allowed_vcs_cf,
        )
        if not ok:
            refused.append({"id": _row_id(rec), "name": name, "size": size_txt, "code": code, "why": why})
            continue
        groups = partner_group_indices(rec, pgroups)
        conflict = next(((g, used_partners[g]) for g in groups if g in used_partners), None)
        if conflict is not None:
            refused.append({
                "id": _row_id(rec), "name": name, "size": size_txt, "code": "SA-RESIZE-53",
                "why": "Partner %s is already in this request. Leave one partner off and request it separately." % conflict[1],
            })
            continue
        for g in groups:
            used_partners[g] = name
        cpu_hot = _hot_add_value(rec, "cpu_hot_add")
        mem_hot = _hot_add_value(rec, "mem_hot_add")
        power = str(vm_info.get("power") or "")
        mp = mode_preview(opts["old_cpu"], opts["old_mem_mb"], opts["default_cpu"], opts["default_mem_mb"], power, cpu_hot, mem_hot)
        run_at_iso = ""
        if isinstance(rec.get("run_at"), dt.datetime):
            run_at_iso = rec["run_at"].replace(tzinfo=dt.timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z").strip()
        vms_out.append({
            "id": _row_id(rec),
            "name": name,
            "vcenter": _clean_text(rec.get("vcenter") or "", 120),
            "cluster": _clean_text(rec.get("cluster") or "", 120),
            "svc": _clean_text(vm_info.get("svc") or "", 120),
            "os": _clean_text(rec.get("guest_os") or "", 120),
            "windows": bool(rec.get("windows")),
            "lane": str(rec.get("next_step") or ""),
            "old_cpu": opts["old_cpu"],
            "old_mem_mb": opts["old_mem_mb"],
            "sug_cpu": opts["sug_cpu"],
            "sug_mem_mb": opts["sug_mem_mb"],
            "default_cpu": opts["default_cpu"],
            "default_mem_mb": opts["default_mem_mb"],
            "cpu_options": opts["cpu_options"],
            "mem_options_mb": opts["mem_options_mb"],
            "power": _clean_text(power, 60),
            "cpu_hot_add": cpu_hot,
            "mem_hot_add": mem_hot,
            "mode": mp,
            "notes": notes,
            "locked": False,
            "run_text": run_at_iso,
        })

    return {
        "mode": "resize",
        "max_vms": max_vms,
        "partners_configured": bool(pgroups),
        "partner_warning": "" if pgroups else "Cluster partners are not known here. Check before approving.",
        "when_text": "Starts right after the approval. Approval expires after 24 hours.",
        "vms": vms_out,
        "refused": refused,
        "over_cap": len(vms_out) > max_vms,
    }


def _safe_int_or_none(v):
    return v if is_int_strict(v) and 0 <= v < 2 ** 31 else None


def parse_plan_artifact(raw_plan):
    """Sanitize and bound untrusted vm_resize_plan artifact from AAP. Returns dict or None."""
    if not isinstance(raw_plan, dict):
        return None
    if type(raw_plan.get("version")) is not int or raw_plan.get("version") != 1:
        return None
    raw_vms = raw_plan.get("vms")
    if not isinstance(raw_vms, list):
        return None
    vms = []
    for r in raw_vms[:MAX_PLAN_VMS]:
        if not isinstance(r, dict):
            continue
        vc_u = str(r.get("vc_uuid") or "")
        vm_u = str(r.get("vm_uuid") or "")
        if not (is_valid_uuid(vc_u) and is_valid_uuid(vm_u)):
            continue
        old_c = _safe_int_or_none(r.get("old_cpu"))
        new_c = _safe_int_or_none(r.get("new_cpu"))
        old_m = _safe_int_or_none(r.get("old_memory_mb"))
        new_m = _safe_int_or_none(r.get("new_memory_mb"))
        if None in (old_c, new_c, old_m, new_m):
            continue
        m = str(r.get("mode") or "")
        warns = [_clean_text(w, 240) for w in (r.get("warnings") or [])[:MAX_WARNINGS] if _clean_text(w, 240)] if isinstance(r.get("warnings"), list) else []
        run_id = str(r.get("run_id") or "")
        vms.append({
            "vc_uuid": vc_u,
            "vm_uuid": vm_u,
            "run_id": run_id if is_valid_uuid(run_id) else "",
            "name": _clean_text(r.get("name") or vm_u, 200),
            "vcenter": _clean_text(r.get("vcenter") or "", 120),
            "moid": _clean_text(r.get("moid") or "", 64),
            "old_cpu": old_c,
            "new_cpu": new_c,
            "old_memory_mb": old_m,
            "new_memory_mb": new_m,
            "mode": m if m in MODES else "shutdown",
            "mode_reason": _clean_text(r.get("mode_reason") or "", 200),
            "warnings": warns,
        })
    refused = []
    raw_ref = raw_plan.get("refused")
    if isinstance(raw_ref, list):
        for r in raw_ref[:MAX_REFUSED_VMS]:
            if not isinstance(r, dict):
                continue
            code = _clean_text(r.get("code") or "", 32)
            refused.append({
                "vc_uuid": _clean_text(r.get("vc_uuid") or "", 64),
                "vm_uuid": _clean_text(r.get("vm_uuid") or "", 64),
                "name": _clean_text(r.get("name") or r.get("vm_uuid") or "", 200),
                "code": code,
                "why": _clean_text(r.get("why") or "", 240),
            })
    rj = raw_plan.get("restore_job")
    if rj is not None and not is_valid_job_id(rj):
        return None
    restore_job = int(rj) if rj is not None else None
    return {
        "version": 1,
        "workflow_job": _clean_text(raw_plan.get("workflow_job") or "", 24),
        "check_job": _clean_text(raw_plan.get("check_job") or "", 24),
        "requested_by": _clean_text(raw_plan.get("requested_by") or "", 160),
        "reason": _clean_text(raw_plan.get("reason") or "", 200),
        "when": "now_after_approval",
        "restore_job": restore_job,
        "vms": vms,
        "refused": refused,
    }


def _parse_one_result_row(r):
    if not isinstance(r, dict):
        return None
    vc_u = str(r.get("vc_uuid") or "")
    vm_u = str(r.get("vm_uuid") or "")
    if not (is_valid_uuid(vc_u) and is_valid_uuid(vm_u)):
        return None
    outcome = str(r.get("outcome") or "")
    if outcome not in OUTCOMES:
        return None
    old_c = _safe_int_or_none(r.get("old_cpu"))
    new_c = _safe_int_or_none(r.get("new_cpu"))
    old_m = _safe_int_or_none(r.get("old_memory_mb"))
    new_m = _safe_int_or_none(r.get("new_memory_mb"))
    if None in (old_c, new_c, old_m, new_m):
        return None
    fin_c = _safe_int_or_none(r.get("final_cpu")) if r.get("final_cpu") is not None else None
    fin_m = _safe_int_or_none(r.get("final_memory_mb")) if r.get("final_memory_mb") is not None else None
    m = str(r.get("mode") or "")
    code = _clean_text(r.get("code") or "", 32)
    mins = r.get("minutes")
    if isinstance(mins, bool) or not isinstance(mins, (int, float)) or not 0 <= mins <= 1000000:
        mins = None
    else:
        mins = round(float(mins), 2)
    return {
        "vc_uuid": vc_u,
        "vm_uuid": vm_u,
        "name": _clean_text(r.get("name") or vm_u, 200),
        "vcenter": _clean_text(r.get("vcenter") or "", 120),
        "old_cpu": old_c,
        "old_memory_mb": old_m,
        "new_cpu": new_c,
        "new_memory_mb": new_m,
        "final_cpu": fin_c,
        "final_memory_mb": fin_m,
        "mode": m if m in MODES else "shutdown",
        "outcome": outcome,
        "code": code,
        "why": _clean_text(r.get("why") or "", 240),
        "fix": JOB_CODE_FIX.get(code, ""),
        "minutes": mins,
    }


def parse_result_artifact(raw_result):
    """Sanitize and bound untrusted vm_resize_result artifact from AAP. Returns dict or None."""
    if not isinstance(raw_result, dict):
        return None
    if type(raw_result.get("version")) is not int or raw_result.get("version") != 1:
        return None
    raw_rows = raw_result.get("results")
    if not isinstance(raw_rows, list) or len(raw_rows) > MAX_LOG_RESULTS:
        return None
    if not isinstance(raw_result.get("stopped"), bool):
        return None
    rows = []
    seen = set()
    for r in raw_rows:
        if isinstance(r, dict) and is_valid_uuid(r.get("vc_uuid")) and is_valid_uuid(r.get("vm_uuid")):
            key = (r["vc_uuid"].lower(), r["vm_uuid"].lower())
            if key in seen:
                return None
            seen.add(key)
        parsed = _parse_one_result_row(r)
        if parsed is not None:
            rows.append(parsed)
    wf_j = _clean_text(raw_result.get("workflow_job") or "", 24)
    ap_j = _clean_text(raw_result.get("apply_job") or "", 24)
    return {
        "version": 1,
        "workflow_job": wf_j,
        "apply_job": ap_j,
        "stopped": raw_result["stopped"],
        "stop_reason": _clean_text(raw_result.get("stop_reason") or "", 300),
        "results": rows,
    }


def parse_result_log_lines(lines):
    """Parse untrusted job log lines for 'SA-RESIZE-RESULT {compact JSON}'.

    Malformed, duplicate-key, oversized, or wrong-shape lines are silently skipped.
    Deduplicates by (vc_uuid, vm_uuid) keeping the latest valid row, capped at MAX_LOG_RESULTS.
    """
    if not lines:
        return []
    out = []
    by_key = {}
    for line in lines:
        if not isinstance(line, str):
            continue
        idx = line.find(RESULT_LOG_PREFIX)
        if idx < 0:
            continue
        payload = line[idx + len(RESULT_LOG_PREFIX):].strip()
        if not payload or len(payload) > MAX_LOG_LINE_LEN or not payload.startswith("{"):
            continue
        try:
            obj = _strict_json_loads(payload)
        except (ValueError, TypeError, RecursionError):
            continue
        parsed = _parse_one_result_row(obj)
        if parsed is None:
            continue
        k = (parsed["vc_uuid"].lower(), parsed["vm_uuid"].lower())
        if k in by_key:
            out[by_key[k]] = parsed
        elif len(out) < MAX_LOG_RESULTS:
            by_key[k] = len(out)
            out.append(parsed)
    return out


def build_restore_model(apply_job_id, *, fetch_job_fn, fetch_wf_fn, fetch_nodes_fn, visible_wf_fn, workflow_name=DEFAULT_WORKFLOW, max_vms=MAX_VMS):
    """Verify an apply job and build the swapped locked restore form model.

    Returns (http_code, doc).
    """
    if not is_valid_job_id(apply_job_id):
        return 400, error_body("SA-RESIZE-43", "Invalid restore job id.")
    jid = int(apply_job_id)

    code, job = fetch_job_fn(jid)
    if code in (403, 404):
        return 404, error_body("SA-RESIZE-55", CODE_TEXT["SA-RESIZE-55"])
    if code != 200 or not isinstance(job, dict):
        return 502, error_body("SA-RESIZE-42", "Could not read apply job %d from AAP." % jid)

    # Resolve visibility before disclosing the step, status or presence of a result.
    art = job.get("artifacts") if isinstance(job.get("artifacts"), dict) else {}
    raw = art.get("vm_resize_result")
    summary = job.get("summary_fields")
    source = summary.get("source_workflow_job") if isinstance(summary, dict) else None
    wf_id_raw = source.get("id") if isinstance(source, dict) else None
    if wf_id_raw is None and isinstance(raw, dict):
        wf_id_raw = raw.get("workflow_job")
    if not is_valid_job_id(wf_id_raw) or not visible_wf_fn(int(wf_id_raw)):
        return 404, error_body("SA-RESIZE-55", CODE_TEXT["SA-RESIZE-55"])

    wf_id = int(wf_id_raw)
    wf_code, wf = fetch_wf_fn(wf_id)
    if wf_code in (403, 404):
        return 404, error_body("SA-RESIZE-55", CODE_TEXT["SA-RESIZE-55"])
    if wf_code != 200 or not isinstance(wf, dict):
        return 502, error_body("SA-RESIZE-42", "Could not read workflow job %d from AAP." % wf_id)
    pb = str(job.get("playbook") or "").replace("\\", "/").lstrip("./")
    if (job.get("launch_type") != "workflow" or pb != APPLY_PLAYBOOK
            or job.get("status") not in DONE or job.get("job_type") != "run"):
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])
    res = parse_result_artifact(raw)
    if res is None or res["apply_job"] != str(jid) or res["workflow_job"] != str(wf_id):
        return 409, error_body("SA-RESIZE-57", CODE_TEXT["SA-RESIZE-57"])
    wf_tpl = ((wf.get("summary_fields") or {}).get("workflow_job_template") or {})
    wf_name = str(wf_tpl.get("name") or wf.get("name") or "")
    if wf_name != workflow_name:
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])

    nodes_code, nodes_doc = fetch_nodes_fn(wf_id)
    nodes = nodes_doc.get("results") if (nodes_code == 200 and isinstance(nodes_doc, dict) and isinstance(nodes_doc.get("results"), list)) else None
    if not nodes or nodes_doc.get("next") or len(nodes) != 3:
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])
    by_ident = {str(n.get("identifier") or ""): n for n in nodes if isinstance(n, dict)}
    if set(by_ident) != {"check", "approve", "apply"}:
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])
    check_node = by_ident["check"]
    apply_node = by_ident["apply"]
    if apply_node.get("job") != jid or not is_valid_job_id(check_node.get("job")):
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])

    ck_code, ck_job = fetch_job_fn(int(check_node["job"]))
    if ck_code != 200 or not isinstance(ck_job, dict):
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])
    ck_art = ck_job.get("artifacts") if isinstance(ck_job.get("artifacts"), dict) else {}
    plan = parse_plan_artifact(ck_art.get("vm_resize_plan"))
    if plan is None:
        return 409, error_body("SA-RESIZE-56", CODE_TEXT["SA-RESIZE-56"])
    if plan["restore_job"] is not None:
        return 409, error_body("SA-RESIZE-58", CODE_TEXT["SA-RESIZE-58"])

    plan_by_key = {(p["vc_uuid"].lower(), p["vm_uuid"].lower()): p for p in plan["vms"]}
    vms_out = []
    for r in res["results"]:
        if r["outcome"] != "changed":
            continue
        if (r["final_cpu"], r["final_memory_mb"]) != (r["new_cpu"], r["new_memory_mb"]):
            continue
        k = (r["vc_uuid"].lower(), r["vm_uuid"].lower())
        p = plan_by_key.get(k)
        if not p or not is_valid_uuid(p["run_id"]):
            continue
        if r["old_memory_mb"] < 2048 or (r["old_cpu"], r["old_memory_mb"]) == (r["final_cpu"], r["final_memory_mb"]):
            continue
        # Restore reverses the change: old_cpu/old_mem are current (final), new_cpu/new_mem are original old.
        mp = mode_preview(r["final_cpu"], r["final_memory_mb"], r["old_cpu"], r["old_memory_mb"], "unknown", None, None)
        vms_out.append({
            "id": "%s:%s" % (r["vc_uuid"], r["vm_uuid"]),
            "vc_uuid": r["vc_uuid"],
            "vm_uuid": r["vm_uuid"],
            "run_id": p["run_id"],
            "name": r["name"],
            "vcenter": r["vcenter"],
            "cluster": "",
            "svc": "",
            "old_cpu": r["final_cpu"],
            "old_mem_mb": r["final_memory_mb"],
            "default_cpu": r["old_cpu"],
            "default_mem_mb": r["old_memory_mb"],
            "cpu_options": [r["old_cpu"]],
            "mem_options_mb": [r["old_memory_mb"]],
            "mode": mp,
            "notes": ["Swapped back to the size before apply job %d. The check job verifies current size and power." % jid],
            "locked": True,
        })

    if not vms_out:
        return 409, error_body("SA-RESIZE-59", CODE_TEXT["SA-RESIZE-59"])

    return 200, {
        "mode": "restore",
        "restore_job": jid,
        "workflow_job": wf_id,
        "max_vms": int(max_vms or MAX_VMS),
        "partners_configured": False,
        "partner_warning": "",
        "when_text": "Starts right after the approval. Approval expires after 24 hours.",
        "default_reason": "Put the old size back (apply job %d)" % jid,
        "vms": vms_out,
        "refused": [],
        "over_cap": len(vms_out) > int(max_vms or MAX_VMS),
    }


def build_launch_payload(body, *, read_raw_vm_fn, restore_model_fn, now_ts, hide_choices, live_doc, policy, allowed_vcs_cf, zone="Europe/Berlin"):
    """Validate POST /api/ops/resize body and build exact contract vm_resize_request JSON.

    Returns (http_code, req_json_str, meta_dict) on success or (http_code, None, error_dict) on refusal.
    """
    if not isinstance(body, dict):
        return 400, None, error_body("SA-RESIZE-43", CODE_TEXT["SA-RESIZE-43"])

    # Allow optional confirmation key handled by the portal wrapper (caller strips or leaves it).
    keys = set(body.keys())
    is_restore = "restore_job" in keys
    expected = {"reason", "restore_job", "vms"} if is_restore else {"reason", "vms"}
    if keys != expected:
        return 400, None, error_body("SA-RESIZE-43", "Unexpected or missing fields in resize request.")

    reason, r_err = check_reason(body.get("reason"))
    if r_err is not None:
        return 400, None, error_body(r_err[0], r_err[1])

    raw_vms = body.get("vms")
    max_vms = int(policy.get("max_vms") or MAX_VMS)
    if not isinstance(raw_vms, list) or len(raw_vms) < 1:
        return 400, None, error_body("SA-RESIZE-45", "Select at least 1 VM.")
    if len(raw_vms) > max_vms:
        return 400, None, error_body("SA-RESIZE-45", "At most %d VMs per request." % max_vms)

    if is_restore:
        rj = body.get("restore_job")
        if not is_valid_job_id(rj):
            return 400, None, error_body("SA-RESIZE-43", "Invalid restore job id.")
        rj_int = int(rj)
        code, rmodel = restore_model_fn(rj_int)
        if code != 200:
            return code, None, rmodel
        avail = {v["id"].casefold(): v for v in rmodel.get("vms") or ()}
        seen = set()
        contract_vms = []
        summary_names = []
        for item in raw_vms:
            if not isinstance(item, dict) or set(item.keys()) != {"id"}:
                return 400, None, error_body("SA-RESIZE-43", "Each restore item must contain only id.")
            vid = item.get("id")
            if not isinstance(vid, str) or not vid or len(vid) > MAX_ID_LEN or _has_control(vid):
                return 400, None, error_body("SA-RESIZE-43", "Invalid VM id.")
            k = vid.casefold()
            if k in seen:
                return 400, None, error_body("SA-RESIZE-46", CODE_TEXT["SA-RESIZE-46"])
            seen.add(k)
            match = avail.get(k)
            if not match:
                return 409, None, error_body("SA-RESIZE-59", CODE_TEXT["SA-RESIZE-59"])
            contract_vms.append({
                "vc_uuid": match["vc_uuid"],
                "vm_uuid": match["vm_uuid"],
                "run_id": match["run_id"],
                "new_cpu": match["default_cpu"],
                "new_memory_mb": match["default_mem_mb"],
            })
            summary_names.append(match["name"])
        req_obj = {"version": 1, "reason": reason, "restore_job": rj_int, "vms": contract_vms}
        req_json = json.dumps(req_obj, separators=(",", ":"), ensure_ascii=True)
        if len(req_json) > REQUEST_MAX_LEN:
            return 400, None, error_body("SA-RESIZE-43", "Request exceeds 20,000 characters.")
        meta = {
            "restore_job": rj_int,
            "shown": {
                "mode": "Put the old size back (apply job %d)" % rj_int,
                "reason": reason,
                "vms": ", ".join(summary_names),
                "count": len(contract_vms),
            },
        }
        return 200, req_json, meta

    # Normal resize request: re-read every VM row fresh from the DB.
    tz = ops_rightsize._tz(zone) if ops_rightsize is not None else dt.timezone.utc
    today = dt.datetime.fromtimestamp(now_ts, tz).date().isoformat()
    pgroups = policy.get("partner_groups") or ()
    seen_keys = set()
    used_partners = {}
    contract_vms = []
    summary_names = []

    for item in raw_vms:
        if not isinstance(item, dict) or set(item.keys()) != {"id", "new_cpu", "new_memory_mb"}:
            return 400, None, error_body("SA-RESIZE-43", "Each VM item must contain only id, new_cpu, and new_memory_mb.")
        vid = item.get("id")
        new_cpu = item.get("new_cpu")
        new_mem = item.get("new_memory_mb")
        if not isinstance(vid, str) or not vid or len(vid) > MAX_ID_LEN or _has_control(vid):
            return 400, None, error_body("SA-RESIZE-43", "Invalid VM id.")
        if not is_int_strict(new_cpu) or not is_int_strict(new_mem):
            return 400, None, error_body("SA-RESIZE-43", "new_cpu and new_memory_mb must be whole integers.")
        if ":" not in vid:
            return 400, None, error_body("SA-RESIZE-47", CODE_TEXT["SA-RESIZE-47"])
        vc_uuid, vm_key = vid.split(":", 1)
        if not is_valid_uuid(vc_uuid) or not vm_key:
            return 400, None, error_body("SA-RESIZE-47", CODE_TEXT["SA-RESIZE-47"])
        if allowed_vcs_cf is not None and vc_uuid.casefold() not in allowed_vcs_cf:
            return 403, None, error_body("SA-RESIZE-52", CODE_TEXT["SA-RESIZE-52"])
        rec = read_raw_vm_fn(vc_uuid, vm_key)
        if not isinstance(rec, dict):
            return 404, None, error_body("SA-RESIZE-47", CODE_TEXT["SA-RESIZE-47"])
        pair = (str(rec.get("vc_uuid") or "").lower(), str(rec.get("vm_uuid") or "").lower())
        if pair in seen_keys:
            return 400, None, error_body("SA-RESIZE-46", CODE_TEXT["SA-RESIZE-46"])
        seen_keys.add(pair)
        vm_info = _live_vm_info(rec, live_doc)
        hide_mode = ""
        if ops_rightsize is not None:
            hide_mode, _ = ops_rightsize._resolve_hide(rec, vm_info.get("vm_ref"), hide_choices, today)
        ok, code, why, _notes, _opts = check_row_eligibility(
            rec, now_ts=now_ts, hide_mode=hide_mode, policy=policy, allowed_vcs_cf=allowed_vcs_cf,
        )
        if not ok:
            status = 403 if code == "SA-RESIZE-52" else 409
            return status, None, error_body(code, why)
        name = _clean_text(rec.get("name") or vm_key, 200)
        groups = partner_group_indices(rec, pgroups)
        conflict = next(((g, used_partners[g]) for g in groups if g in used_partners), None)
        if conflict is not None:
            return 409, None, error_body(
                "SA-RESIZE-53",
                "Partner %s is already in this request. Leave one partner off and request it separately." % conflict[1],
            )
        for g in groups:
            used_partners[g] = name
        ok_size, size_why = validate_target_size(rec, new_cpu, new_mem, policy)
        if not ok_size:
            return 400, None, error_body("SA-RESIZE-54", size_why)
        contract_vms.append({
            "vc_uuid": str(rec["vc_uuid"]),
            "vm_uuid": str(rec["vm_uuid"]),
            "run_id": str(rec["run_id"]),
            "new_cpu": new_cpu,
            "new_memory_mb": new_mem,
        })
        summary_names.append(name)

    req_obj = {"version": 1, "reason": reason, "restore_job": None, "vms": contract_vms}
    req_json = json.dumps(req_obj, separators=(",", ":"), ensure_ascii=True)
    if len(req_json) > REQUEST_MAX_LEN:
        return 400, None, error_body("SA-RESIZE-43", "Request exceeds 20,000 characters.")
    meta = {
        "restore_job": None,
        "shown": {
            "mode": "Resize VMs",
            "reason": reason,
            "vms": ", ".join(summary_names),
            "count": len(contract_vms),
        },
    }
    return 200, req_json, meta


def summarize_job_resize(plan_raw, result_raw, *, apply_job_id=None, apply_status="", apply_log_lines=None, can_restore=False):
    """Build sanitized view['resize'] dict for rendering on the portal job page."""
    plan = parse_plan_artifact(plan_raw)
    final_result = parse_result_artifact(result_raw)
    live_results = parse_result_log_lines(apply_log_lines) if apply_log_lines else []
    ended_no_result = bool(apply_job_id and apply_status in DONE and final_result is None)
    if plan is None and final_result is None and not live_results and not ended_no_result:
        return None
    is_restore = bool(plan and plan["restore_job"] is not None)
    st = str(apply_status or "").strip().lower()
    changed_count = sum(1 for r in (final_result["results"] if final_result else ()) if r["outcome"] == "changed")
    # Contract 30 Dec 23:50: no saved result = no restore; a restore cannot itself be restored.
    can_restore_vms = bool(
        can_restore
        and plan is not None
        and not is_restore
        and final_result is not None
        and apply_status in DONE
        and is_valid_job_id(apply_job_id)
        and changed_count > 0
    )
    if final_result is not None:
        stage = "done"
    elif ended_no_result:
        stage = "ended"
    elif apply_job_id:
        stage = "apply"
    elif plan is not None:
        stage = "plan"
    else:
        stage = "check"
    return {
        "stage": stage,
        "is_restore": is_restore,
        "plan": plan,
        "apply_job_id": int(apply_job_id) if is_valid_job_id(apply_job_id) else None,
        "apply_status": _clean_text(st, 32),
        "live_results": live_results,
        "final_result": final_result,
        "ended_no_result": ended_no_result,
        "can_restore_vms": can_restore_vms,
        "changed_count": changed_count,
    }
