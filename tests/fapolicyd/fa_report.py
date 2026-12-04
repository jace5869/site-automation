"""Reads the fapolicyd job's web report (site/<page>/latest.json) for the e2e scripts in this folder.

Since 1.146.0 (report rules R1-R9) the report groups its sections: "Changes to approve", "Held back for a person",
"For a person", "Kept: needed by Ansible" and "fapolicyd not installed" hold grouped_items (one per line or text, with
its hosts); the per-server detail is in the "Servers" section's rows; "Not read" is a server row "Not reached". This
module turns that shape into plain lists, so the scripts check the job's content, not the page's layout. A section the
scenario needs but the report lacks raises (Missing), never an empty list; a report that cannot be read fails
both commands (exit 3) - an empty list of lines means the report has none.

    python3 fa_report.py REPORT.json lines        the lines to approve: changes, then the ones held back for a person
    python3 fa_report.py REPORT.json check EXPR   exit 0 when EXPR (python, on r and the helpers below) is true
"""
import json
import sys


class Missing(Exception):
    pass


def load(path):
    r = json.load(open(path))
    r = r.get("report", r)
    if not r.get("sections"):
        raise Missing("no report sections in %s" % path)
    return r


def sections(r):
    return {x["title"]: x for x in r.get("sections", [])}


def section(r, title, need=True):
    s = sections(r).get(title)
    if s is None and need:
        raise Missing("no section %r (sections: %s)" % (title, ", ".join(sections(r))))
    return s or {}


def _items(r, title, need):
    return section(r, title, need).get("grouped_items") or []


def changes(r, need=True):
    """The "Changes to approve" lines (the held-back ones are not in it)."""
    return [g["code"] for g in _items(r, "Changes to approve", need)]


def held(r, need=True):
    """(host, line, why) for each line held back for a person."""
    return [(h, g["code"], g.get("why", "")) for g in _items(r, "Held back for a person", need) for h in g["hosts"]]


def offered(r):
    """Every line the job gives (approvable in fapolicyd_approved): changes, then the held-back ones."""
    out = []
    for line in changes(r, need=False) + [x[1] for x in held(r, need=False)]:
        if line not in out:
            out.append(line)
    return out


def why_rows(r):
    """[hosts, line, why, what it does] for each change and each held-back line (what was "Why each change")."""
    rows = [[", ".join(g["hosts"]), g["code"], g.get("why", ""), g.get("effect", "")] for g in _items(r, "Changes to approve", False)]
    rows += [[", ".join(g["hosts"]), g["code"], g.get("why", ""), g.get("effect", "")] for g in _items(r, "Held back for a person", False)]
    if not rows:
        raise Missing("no changes and nothing held back")
    return rows


def plan(r):
    """"host: line" for what the workflow's approval makes (the changes to approve, by host)."""
    return ["%s: %s" % (h, g["code"]) for g in _items(r, "Changes to approve", True) for h in sorted(g["hosts"])]


def _host_lines(r, title, key, need=True):
    out = []
    for g in _items(r, title, need):
        out += ["%s: %s" % (h, g[key]) for h in g["hosts"]] or [g[key]]
    return out


def person(r, need=True):
    """"host: what" for each item for a person."""
    return _host_lines(r, "For a person", "title", need)


def kept(r):
    """"host: rule" for each rule kept because Ansible needs it."""
    return _host_lines(r, "Kept: needed by Ansible", "code")


def kept_text(r):
    s = section(r, "Kept: needed by Ansible")
    return "%s %s" % (s.get("text", ""), s.get("text_more", ""))


def not_installed(r):
    return [h for g in _items(r, "fapolicyd not installed", True) for h in g["hosts"]]


def servers(r):
    return section(r, "Servers")["servers"]


def not_read(r):
    return [x["host"] for x in servers(r) if x.get("status_label") == "Not reached"]


def server_items(r, host, sub):
    """The items of one server row's sub-section (e.g. "Journal", "Changes to approve")."""
    return [i for x in servers(r) if x["host"] == host for b in x.get("subs", []) if b.get("title") == sub for i in b.get("items", [])]


def main(argv):
    try:
        r = load(argv[1])
        if argv[2] == "lines":
            for line in offered(r):
                print(line)
            return 0
        if argv[2] == "check":
            s = sections(r)
            return 0 if eval(argv[3], dict(globals(), r=r, s=s)) else 1
        raise SystemExit("usage: fa_report.py REPORT.json lines|check EXPR")
    except (Missing, KeyError, IndexError, ValueError) as e:
        print("fa_report: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
