# -*- coding: utf-8 -*-
"""1.159.0: groups on the Operations dashboards (VI & NetApp first; any ops-kit page).

Two kinds, one order of precedence (the page applies it, OpsKit.groups):
  1. groups made on the page - SHARED on the portal (ops-groups.json in the data volume): everyone, the wall TV too,
     sees the same groups. Admins change them; each change is one line in Activity (event ops_groups_changed).
  2. word rules from the settings (portal_ops_groups): a name whose words (split at - _ . and spaces, any case)
     hold one of a rule's words goes to the first such rule.
Everything else is "Not grouped". Never decides access - display only."""
import json
import os
import re
import stat
import tempfile
import threading
import time

SCHEMA = 1
MAX_RULES = 30
MAX_WORDS = 20
MAX_GROUPS = 60
MAX_MEMBERS = 500
MAX_BYTES = 256 * 1024
NAME_MAX = 60
WORD_RX = re.compile(r"^[a-z0-9]{1,40}$")
KEY_RX = re.compile(r"^[A-Za-z0-9_.:@/\-\[\]\",| ]{1,200}$")
PAGES = ("vi-netapp",)


def _name(value):
    s = " ".join(str(value or "").split()).strip()
    if not s or len(s) > NAME_MAX or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s) or any(c in s for c in "<>"):
        return ""
    return s


def parse_rules(raw):
    """portal_ops_groups -> ([{name, words}], [warning]). A mapping {Testing: [test, tst]} or a list of
    {name, words}; order kept (the first rule a name matches wins). Bad entries are skipped and said, never a crash."""
    warnings, out = [], []
    if raw in (None, "", {}, []):
        return out, warnings
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return out, ["portal_ops_groups could not be read (not JSON) - no word groups."]
    if isinstance(raw, dict):
        items = [{"name": k, "words": v} for k, v in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        return out, ["portal_ops_groups must be a mapping (name: [words]) or a list of {name, words} - no word groups."]
    seen = set()
    for i, it in enumerate(items):
        if len(out) >= MAX_RULES:
            warnings.append("portal_ops_groups: more than %d rules - the rest are skipped." % MAX_RULES)
            break
        if not isinstance(it, dict):
            warnings.append("portal_ops_groups rule %d is not {name, words} - skipped." % (i + 1))
            continue
        name = _name(it.get("name"))
        words = it.get("words")
        if isinstance(words, str):
            words = [words]
        if not name or not isinstance(words, list):
            warnings.append("portal_ops_groups rule %d needs a name and a list of words - skipped." % (i + 1))
            continue
        clean = []
        for w in words:
            w = str(w or "").strip().lower()
            if WORD_RX.match(w) and w not in clean:
                clean.append(w)
            elif w:
                warnings.append("portal_ops_groups %s: the word %r is not letters/digits - skipped." % (name, w[:40]))
        if not clean:
            warnings.append("portal_ops_groups %s has no usable word - skipped." % name)
            continue
        if name.casefold() in seen:
            warnings.append("portal_ops_groups: %s is listed twice - the second is skipped." % name)
            continue
        seen.add(name.casefold())
        out.append({"name": name, "words": clean[:MAX_WORDS]})
    return out, warnings


def words_of(name):
    """The words of a host / datastore name: split at - _ . and spaces, lower case (esx-test-bkp01 -> esx, test, bkp01).
    A word with digits at the end also counts without them (bkp01 -> bkp)."""
    out = []
    for w in re.split(r"[-_.\s]+", str(name or "").lower()):
        if not w:
            continue
        out.append(w)
        stem = re.sub(r"[0-9]+$", "", w)
        if stem and stem != w:
            out.append(stem)
    return out


def match_rule(name, rules):
    """(first rule name, [other rule names it also matches]) or ("", [])."""
    ws = set(words_of(name))
    hits = [r["name"] for r in rules or () if ws & set(r["words"])]
    return (hits[0], hits[1:]) if hits else ("", [])


class GroupStore(object):
    """ops-groups.json: the groups made on the page, shared by everyone (and the wall TV)."""

    def __init__(self, folder, log=None, now_fn=None):
        self.path = os.path.join(folder, "ops-groups.json")
        self.folder = folder
        self.log = log
        self.now_fn = now_fn or time.time
        self.lock = threading.RLock()
        self.stamp = None
        self.doc = self._empty()
        self.error = ""

    @staticmethod
    def _empty():
        return {"schema": SCHEMA, "saves": 0, "groups": []}

    def _clean(self, doc):
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("groups"), list):
            raise ValueError("ops-groups.json is not a 1.159.0 groups file")
        groups = []
        for g in doc["groups"][:MAX_GROUPS]:
            if not isinstance(g, dict):
                continue
            name = _name(g.get("name"))
            page = str(g.get("page") or "vi-netapp")
            gid = str(g.get("id") or "")
            if not name or page not in PAGES or not re.match(r"^og_[0-9a-f]{8,32}$", gid):
                continue
            members = [str(m) for m in (g.get("members") or []) if isinstance(m, str) and KEY_RX.match(m)][:MAX_MEMBERS]
            groups.append({"id": gid, "name": name, "page": page, "members": list(dict.fromkeys(members)),
                           "by": str(g.get("by") or "")[:256], "at": str(g.get("at") or "")[:32]})
        return {"schema": SCHEMA, "saves": int(doc.get("saves") or 0), "groups": groups}

    def read(self):
        with self.lock:
            try:
                st = os.lstat(self.path)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError("ops-groups.json is not a regular file")
                stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
                if stamp != self.stamp:
                    if st.st_size > MAX_BYTES:
                        raise ValueError("ops-groups.json is larger than %d bytes" % MAX_BYTES)
                    with open(self.path, "rb") as fh:
                        self.doc = self._clean(json.loads(fh.read().decode("utf-8")))
                    self.stamp = stamp
                self.error = ""
            except FileNotFoundError:
                self.doc, self.stamp, self.error = self._empty(), None, ""
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                self.error = "Groups made on the page could not be read (%s) - word groups only." % str(exc)[:120]
                self.doc, self.stamp = self._empty(), None
            return json.loads(json.dumps(self.doc))

    def _write(self, doc):
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise ValueError("Too many groups or members (the groups file would pass %d bytes)." % MAX_BYTES)
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".ops-groups-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        st = os.lstat(self.path)
        self.stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        self.doc = doc

    def change(self, actor, body):
        """One change from the page (admins only - the caller checks): op create | add | remove | rename | delete.
        revision: the saves counter the page saw (another change since: refused). -> (doc, the Activity line)."""
        if not isinstance(body, dict):
            raise ValueError("Not a change.")
        op = str(body.get("op") or "")
        page = str(body.get("page") or "vi-netapp")
        if page not in PAGES:
            raise ValueError("Unknown page.")
        members = body.get("members") or []
        if not isinstance(members, list) or any(not isinstance(m, str) or not KEY_RX.match(m) for m in members) or len(members) > MAX_MEMBERS:
            raise ValueError("Invalid members.")
        with self.lock:
            doc = self.read()
            if self.error:
                raise ValueError(self.error)
            if str(body.get("revision")) != str(doc["saves"]):
                raise ValueError("The groups changed since this page read them - reload and try again.")
            groups = doc["groups"]
            gid = str(body.get("id") or "")
            g = next((x for x in groups if x["id"] == gid and x["page"] == page), None)
            if op == "create":
                name = _name(body.get("name"))
                if not name:
                    raise ValueError("Give the group a name (at most %d characters, no < >)." % NAME_MAX)
                if any(x["name"].casefold() == name.casefold() and x["page"] == page for x in groups):
                    raise ValueError("A group named %s is there already." % name)
                if len(groups) >= MAX_GROUPS:
                    raise ValueError("At most %d groups." % MAX_GROUPS)
                for x in groups:              # an item is in ONE page group: it moves
                    x["members"] = [m for m in x["members"] if m not in members]
                g = {"id": "og_" + os.urandom(8).hex(), "name": name, "page": page, "members": list(dict.fromkeys(members)),
                     "by": str(actor)[:256], "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now_fn()))}
                groups.append(g)
                line = "New group %s: %s" % (name, ", ".join(members[:8]) + (" +%d more" % (len(members) - 8) if len(members) > 8 else ""))
            elif g is None:
                raise ValueError("That group is gone - reload the page.")
            elif op == "add":
                if not members:
                    raise ValueError("Pick something to add.")
                if len(set(g["members"]) | set(members)) > MAX_MEMBERS:
                    raise ValueError("A group holds at most %d members - nothing was moved." % MAX_MEMBERS)
                for x in groups:
                    if x is not g:
                        x["members"] = [m for m in x["members"] if m not in members]
                g["members"] = list(dict.fromkeys(g["members"] + members))[:MAX_MEMBERS]
                line = "Added to %s: %s" % (g["name"], ", ".join(members[:8]) + (" +%d more" % (len(members) - 8) if len(members) > 8 else ""))
            elif op == "remove":
                g["members"] = [m for m in g["members"] if m not in members]
                line = "Taken out of %s: %s" % (g["name"], ", ".join(members[:8]))
            elif op == "rename":
                name = _name(body.get("name"))
                if not name:
                    raise ValueError("Give the group a name (at most %d characters, no < >)." % NAME_MAX)
                if any(x is not g and x["name"].casefold() == name.casefold() and x["page"] == page for x in groups):
                    raise ValueError("A group named %s is there already." % name)
                line = "Renamed %s to %s" % (g["name"], name)
                g["name"] = name
            elif op == "delete":
                groups.remove(g)
                line = "Deleted group %s (%d member%s)" % (g["name"], len(g["members"]), "" if len(g["members"]) == 1 else "s")
            else:
                raise ValueError("Unknown change.")
            doc["saves"] = int(doc["saves"]) + 1
            self._write(doc)
        if self.log is not None:
            self.log.add({"event": "ops_groups_changed", "actor": actor, "user": actor, "page": "VI & NetApp", "detail": line[:400]})
        return json.loads(json.dumps(doc)), line
