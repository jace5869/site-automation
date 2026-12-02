"""Survey host lists and the audit record shared by Operations jobs."""
import re


def host_names(value):
    names = re.split(r"[,\r\n]", value) if isinstance(value, str) else value
    if not isinstance(names, (list, tuple)) or any(not isinstance(n, str) for n in names):
        raise ValueError("hosts must be a list of names or comma/newline separated text")
    seen, out = set(), []
    for name in names:
        name = name.strip()
        if name and name.casefold() not in seen:
            out.append(name)
            seen.add(name.casefold())
    return out


def audit(action, hosts):
    operation = " ".join(filter(None, (action["action"], action["duration"])))
    return "AUDIT: %s | by %s | AAP job %s | %s | dry run: %s | hosts: %s | reason: %s" % (
        action["job"], action["by"], action["job_id"], operation, "yes" if action["dry_run"] else "no",
        ", ".join(hosts), action["reason"])


class FilterModule:
    def filters(self):
        return {"ops_host_names": host_names, "ops_audit": audit}
