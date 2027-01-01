# Linux - before and after

Take a **Before** snapshot on RHEL 8, 9 or 10 servers before patching, a STIG fix or a new
application. Run **After** once the change is done to see what is new, gone, changed, or could
not be compared on each server.

## Set it up

1. Run **AAP - set up job templates** with `aap_templates_only: ["Linux - before and after"]`.
   It creates the template with the Linux **Machine** credential (sudo), **Limit** and **Job type**
   prompted, and a **Step** survey (`before` or `after`).
2. Works with ansible-core 2.16 and newer on a closed network (`ansible.builtin` modules only).
   For RHEL 8 on core 2.17+, set `ansible_python_interpreter` (see `playbooks/group_vars/rhel8_all.yml`).

## Run it

1. **Before the change:** launch **Linux - before and after** with a **Limit** (for example
   `app01.corp.example.mil`) and `before_after_step: before`. Run **Check** first to preview;
   Check writes nothing. **Run** saves `before-<UTC>.json` (mode `0600`) in
   `/var/lib/site-automation/before-after/` (mode `0700`, root only) and keeps earlier Before files.
2. **Make the change** (patching, STIG remediation, application install).
3. **After the change:** launch the same template with `before_after_step: after`. It saves
   `after-<UTC>.json`, compares it with the newest Before file on each server, and prints the
   differences per server. Differences do not fail the job. If no Before file exists on a server,
   the job says so clearly and writes nothing there.

## What each snapshot records

| Topic | Source | Recorded value (and what is ignored) |
|---|---|---|
| `packages` | `rpm -qa` | Sorted version list per `name.arch` (multiple kernels stay visible). |
| `services` | `systemctl list-unit-files`, `list-units` | `enabled:<unit>` state and `running:<unit>` `<active>/<sub>`. |
| `ports` | `ss -H -l -t -u -n -p` | Sorted program names per `<tcp\|udp> <addr>:<port>` (PID changes alone are ignored). |
| `mounts` | `/proc/self/mounts` | `<fstype> <sorted options>` per mount point; kernel and self-changing runtime mounts (`/proc`, `/sys`, `/run`, container storage) are left out, `/tmp` and `/dev/shm` are kept. |
| `accounts` | `/etc/passwd`, `/etc/group` | Numeric ID only for `user:<name>` and `group:<name>` (no other fields). |

A missing or failing command marks only its topic `unavailable` or `incomplete` with a note; the
other topics are still taken. A topic that is not `ok` on both sides is listed under
**Not compared** and is never reported as unchanged.

## Settings and CLI

| Setting | Default | What it does |
|---|---|---|
| `before_after_step` | `before` | `before` takes and keeps a Before snapshot; `after` takes After and compares with the newest Before. |
| `before_after_dir` | `/var/lib/site-automation/before-after` | Root-only folder for snapshots on each server (symlinks refused). |
| `before_after_timeout` | `30` | Per-command timeout in seconds for `rpm`, `systemctl` and `ss`. |

Direct CLI on a server (`roles/linux_before_after/files/server_snapshot.py`, Python 3.6–3.14):

```text
server_snapshot.py take --out FILE [--root DIR]
server_snapshot.py compare BEFORE AFTER [--json FILE] [--csv FILE] [--other-host]
```

Exit codes for `compare`: `0` = all topics compared, no difference; `1` = differences found;
`3` = no difference found in compared topics, but at least one topic could not be compared;
`2` = error (one line on stderr, including different hosts without `--other-host` or broken files).
`--json` and spreadsheet-safe `--csv` are written atomically with mode `0600` (symlinks refused);
uncompared topics appear in `--csv` with `change=not_compared`.
