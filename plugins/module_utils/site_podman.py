"""Owner-local Podman reads. Project inspect output before crossing the SSH boundary."""
from collections import deque
import json
import os
import re
import selectors
import subprocess
import time


def records(output):
    if not output.strip():
        return []
    try:
        values = json.loads(output)
    except ValueError:
        values = [json.loads(line) for line in output.splitlines() if line.strip()]
    if values is None:
        return []
    rows = values if isinstance(values, list) else [values]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected Podman JSON objects")
    return rows


_SENSITIVE = r"(?:pass|pwd|secret|token|key|auth|credential|cookie|session|private)"
_KEY = r"[\w.-]*" + _SENSITIVE + r"[\w.-]*"
_FIELD = re.compile(r"(?i)(?:\b" + _KEY + r"""["']?[ \t]*[=:]|--""" + _KEY + r"(?:[=:]|[ \t]+))[ \t]*"
                    r"""("(?:\\.|[^"\\\n])*"|'(?:''|\\.|[^'\\\n])*'|[^\s;,]+)""")
_AUTH = re.compile(r"(?i)\b(?:Bearer|Basic)[ \t]+([^\s;,]+)")
_URL = re.compile(r"://([^/@\s]+:[^/@\s]*)@")
# two separate rules, both applied: a JWT-like run and a long base64 run can overlap (1.162.2 gate)
_JWT = re.compile(r"(?=(eyJ[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*){0,2}))")  # every start, overlaps too
_TOKEN = re.compile(r"([A-Za-z0-9+/]{32,}={0,2})")
# 1.168.0 field: the standard image-description labels (Red Hat/UBI, Kubernetes, OpenShift, Buildah, label-schema, AAP EEs)
# are shown too; their values still go through scrub(), and a key that looks secret stays [redacted]
_ALLOWED_LABEL = re.compile(r"(?:io\.(?:podman|containers|k8s|openshift|buildah)\.|org\.opencontainers\.image\.|com\.docker\.compose\."
                            r"|com\.redhat\.|org\.label-schema\.|(?:architecture|build-date|cpe|description|distribution-scope|"
                            r"maintainer|name|release|summary|url|vcs-ref|vcs-type|vendor|version|ansible-execution-environment)$)")


def env_values(raw):
    """the env values to redact, longest first - also the trimmed value and each line of a multi-line value"""
    found = set()
    for entry in (raw.get("Config") or {}).get("Env") or []:
        v = entry.partition("=")[2]
        found.update(x for x in [v, v.strip()] + v.splitlines() if len(x) >= 6)
    return sorted(found, key=len, reverse=True)


def scrub(value, values=(), *, path=False):
    if not isinstance(value, str):
        return value
    # Match the original text so overlapping rules cannot expose part of an env value.
    # A path (1.162.2) gets the same rules one segment at a time, so "/var/lib/containers/storage" is not one long
    # token; Podman's own 64-character hex IDs in a path stay readable.
    pieces = [(m.start(), m.group()) for m in re.finditer(r"[^/]+", value)] if path else [(0, value)]
    spans = []
    for offset, text in pieces:
        found = [m.span(1) for pattern in (_URL, _AUTH, _FIELD, _JWT) for m in pattern.finditer(text)]
        if not (path and re.fullmatch(r"[0-9a-f]{64}", text)):
            found += [m.span(1) for m in _TOKEN.finditer(text)]
        spans += [(offset + a, offset + b) for a, b in found]
    for secret in values:
        start = value.find(secret)
        while start >= 0:
            spans.append((start, start + len(secret)))
            start = value.find(secret, start + 1)
    parts, end = [], 0
    for start, stop in sorted(spans):
        if start >= end:
            parts.extend((value[end:start], "[redacted]"))
        end = max(end, stop)
    return "".join(parts) + value[end:]


def summary(raw):
    cfg = raw.get("Config") or {}
    state = raw.get("State") or {}
    health = state.get("Health") or state.get("Healthcheck") or {}
    logs = health.get("Log") or []
    values = env_values(raw)
    labels = {k: (scrub(v, values) if (k == "PODMAN_SYSTEMD_UNIT" or _ALLOWED_LABEL.match(k))
                  and not re.search(_SENSITIVE, k, re.I) else "[redacted]")
              for k, v in (cfg.get("Labels") or {}).items()}
    args = cfg.get("Cmd")
    if raw.get("Path"):
        args = [raw["Path"]] + (raw.get("Args") or [])
    elif cfg.get("Entrypoint"):
        entrypoint = cfg["Entrypoint"]
        args = entrypoint + (args or []) if isinstance(entrypoint, list) and isinstance(args or [], list) else None
    if not isinstance(args, list):
        args = None
    command = [scrub(os.path.basename(args[0]), values), "+%d args" % (len(args) - 1)] if args else []
    out = dict(name=str(raw.get("Name", "")).lstrip("/"), image=raw.get("ImageName"),
               digest=raw.get("ImageDigest") or raw.get("Image"), state=state.get("Status"), health=health.get("Status"),
               created=raw.get("Created"), pod=raw.get("Pod"),
               started=state.get("StartedAt"), restarts=raw.get("RestartCount"), ports=(raw.get("NetworkSettings") or {}).get("Ports"),
               command=command if args is not None else None,
               mounts=[{k: scrub(x.get(k), values, path=k in ("Source", "Destination")) for k in ("Type", "Source", "Destination", "RW")}
                       for x in raw.get("Mounts") or []], labels=labels,
               unit=labels.get("PODMAN_SYSTEMD_UNIT") or labels.get("io.containers.systemd.unit"))
    limits = raw.get("HostConfig") or {}
    quota, period = limits.get("CpuQuota"), limits.get("CpuPeriod")
    if isinstance(quota, int) and quota > 0 and isinstance(period, int) and period > 0:
        out["cpu_quota_percent"] = 100 * quota / period
    elif isinstance(limits.get("NanoCpus"), int) and limits["NanoCpus"] > 0:
        out["cpu_quota_percent"] = limits["NanoCpus"] / 1e7
    last = logs[-1] if logs else {}
    code = last.get("ExitCode")
    # 1.162.0 cut: the exit code only - no health check output text is kept
    out["health_exit_code"] = code if type(code) is int else None
    out.update(id=raw.get("Id") or raw.get("ID"), env_names=[entry.partition("=")[0] for entry in cfg.get("Env") or []])
    return bounded_summary(out)


def bounded_summary(row, limit=16384):
    """Keep valid, structured JSON even for one oversized inspect field."""
    if len(json.dumps(row)) <= limit:
        return row
    row = dict(row)
    marker = "... truncated"
    # Drop the largest detail first so a huge mount list does not erase small labels.
    details = ("labels", "mounts", "command")
    for fields in (details, sorted(set(row).difference(details, {"id"}))):
        for field in sorted(fields, key=lambda k: len(json.dumps(row.get(k))), reverse=True):
            if len(json.dumps(row.get(field))) > len(json.dumps(marker)):
                row[field] = marker
                if len(json.dumps(row)) <= limit:
                    return row
    return row


def runtime(owner):
    # Inventory connection variables can override become_user. Refuse the wrong storage.
    actual = subprocess.check_output(["id", "-un"]).decode().strip()
    if actual != owner:
        raise OSError("effective owner differs from requested owner")
    if os.geteuid():
        path = "/run/user/%d" % os.geteuid()
        if not os.path.isdir(path):
            raise OSError("owner runtime directory missing")
        os.environ["XDG_RUNTIME_DIR"] = path


def call(args, timeout):
    return subprocess.run(["podman", "--remote=false"] + args, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT if args[0] == "logs" else subprocess.PIPE, timeout=timeout, check=True).stdout.decode("utf-8", "replace")


def event_records(args, timeout, limit):
    """Podman emits JSON lines. Bound time, line size and the number kept in memory."""
    latest = deque(maxlen=limit + 1)
    deadline = time.monotonic() + timeout
    with subprocess.Popen(["podman", "--remote=false"] + args, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc, selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        tail = b""
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not selector.select(left):
                    raise subprocess.TimeoutExpired("podman events", timeout)
                chunk = os.read(proc.stdout.fileno(), 65536)
                lines = (tail + chunk).split(b"\n")
                tail = lines.pop()
                if len(tail) > 1024 * 1024:
                    raise ValueError("oversized event")
                for line in lines:
                    if line.strip():
                        latest.append(json.loads(line))
                if not chunk:
                    if tail.strip():
                        latest.append(json.loads(tail))
                    break
            if proc.wait(timeout=max(0, deadline - time.monotonic())):
                raise subprocess.CalledProcessError(proc.returncode, "podman events")
        finally:
            if proc.poll() is None:
                proc.kill()
    return list(latest)


def collect(since, until, limit, timeout, run=call, read_events=event_records):
    errors = []

    def read(label, args):
        try:
            return records(run(args + ["--format", "json"], timeout))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append("SA-PODINV-02 %s (%s)" % (label, type(exc).__name__))
            return []

    ps = read("ps", ["ps", "-a"])
    ids = [r.get("Id") or r.get("ID") or r.get("id") for r in ps]
    containers = []
    owner_values = set()
    for i in range(0, len(ids), 64):
        batch = [x for x in ids[i:i+64] if isinstance(x, str) and re.fullmatch("[0-9a-f]{12,64}", x)]
        if batch:
            try:
                inspected = records(run(["container", "inspect"] + batch + ["--format", "json"], timeout))
            except (OSError, ValueError, subprocess.SubprocessError):
                inspected = [row for cid in batch for row in read("inspect", ["container", "inspect", cid])]
            for raw in inspected:
                owner_values.update(env_values(raw))
                containers.append(summary(raw))
    if len(containers) != len(ps):
        errors.append("SA-PODINV-02: some listed containers could not be inspected")
    stats = read("stats", ["stats", "--no-stream"])
    stats_by_name = {s.get("Name") or s.get("name"): s for s in stats}
    for row in containers:
        s = stats_by_name.get(row["name"], {})
        row.update(cpu=next((s[k] for k in ("CPU", "CPUPerc", "cpu_percent", "CPUPercent")
                             if s.get(k) not in (None, "")), None),
                   memory=s.get("MemUsage") or s.get("mem_usage"))
    df = [{k.lower(): v for k, v in r.items()} for r in read("system df", ["system", "df"])]
    images = [dict(id=r.get("Id") or r.get("ID") or r.get("id"), names=r.get("Names") or r.get("names") or r.get("RepoTags"), size=r.get("size", r.get("Size")))
              for r in read("images", ["images"])]
    volumes = [dict(name=scrub(r.get("Name"), owner_values, path=True), driver=r.get("Driver"),
                    mount=scrub(r.get("Mountpoint"), owner_values, path=True))
               for r in read("volumes", ["volume", "ls"])]
    try:
        events = read_events(["events", "--since", since, "--until", until, "--format", "json"], timeout, limit)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        events = []
        errors.append("SA-PODINV-02 events (%s)" % type(exc).__name__)
    notes = ["Event limit reached"] if len(events) > limit else []
    return dict(containers=containers, images=images, volumes=volumes, errors=errors, notes=notes,
                disk=[{k: r.get(k.lower()) for k in ("Type", "Size", "RawSize")} for r in df],
                events=[{k: r.get(k, r.get(k.lower())) for k in ("ID", "Name", "Status", "Type", "Time", "HealthStatus", "ContainerExitCode")}
                        for r in events[-limit:]], event_until=until if not any("02 events" in e for e in errors) else "")
