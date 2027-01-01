# Linux - before and after

Use this job before patching, a STIG fix, or a new application on RHEL 8, 9 or 10 servers to see
what changed on each server afterwards. Set it up in AAP by syncing the project and running
**AAP - set up job templates** with `aap_templates_only: ["Linux - before and after"]`. It works on
RHEL 8 (platform-python 3.6) with the newest ansible-core.

## Before, the change, After

1. **Before:** run **Linux - before and after** with a **Limit** (for example
   `app01.corp.example.mil`) and `before_after_step: before`. **Check** previews without writing.
   **Run** saves `before-<UTC>.json` under `/var/lib/site-automation/before-after/` (root only).
2. **The change:** apply your patches, STIG fixes, or application install.
3. **After:** run the same template with `before_after_step: after`. It saves `after-<UTC>.json`
   and compares it with the newest Before file on each server. Differences do not fail the job. If
   a server has no Before file yet, the job says so in one line, writes nothing, and does not fail
   that server (Check mode says the same).

## How to read the result

Each server prints one short list of lines:

- **Not compared** comes first whenever a source was missing or failed on either side; an unread
  topic is never called unchanged.
- Topics follow in order: `services`, `ports`, `accounts`, `mounts`, `packages`. Each shows counts
  for `new`, `gone`, and `changed`, up to 10 entries, and `and N more` when there are more.
- The full comparison stays on the server beside the snapshots as JSON and spreadsheet-safe CSV;
  the job output prints both paths.

## What it does not compare

It compares installed RPM packages, systemd service states, listening TCP/UDP ports (ignoring PID
changes alone), persistent mounts (`/tmp` and `/dev/shm` kept), and local user/group numbers. It
does **not** compare contents of files, configuration settings, or kernel parameters (`sysctl`).
To cut noise, it leaves out services that start and stop by themselves (sessions, connections, static
units, smart card and `sssd` helpers), except when they failed, and groups temporary wildcard UDP ports
under `udp temporary port` by program name. For mounts, it leaves out kernel/runtime mounts, mounts
below `autofs`, and container mounts (`overlay`, `/var/lib/containers`, `/run`, `netns`, container
`shm`), and records device names, network sources, and bind roots without disk UUIDs.

## Old snapshots

Every Before snapshot is kept; nothing is deleted automatically. To remove only this job's old
snapshot and comparison files on a server (for example older than 30 days):

```text
find /var/lib/site-automation/before-after -maxdepth 1 -type f \
  \( -name 'before-*.json' -o -name 'after-*.json' \
  -o -name 'compare-*.json' -o -name 'compare-*.csv' \) -mtime +30 -delete
```
