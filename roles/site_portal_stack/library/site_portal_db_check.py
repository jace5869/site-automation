#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.101.2: the deploy's look at the report database login it gives the portal (the secret site-portal-reportdb): it logs
in, reads its own grants and whether the AD job's runs are there yet. Read only, never fails the deploy: what it finds is
said (a login that can write: a warning - the portal only reads, the read-only account report_reader is enough).
Runs where the deploy runs (the execution environment: PyMySQL)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_portal_db_check
short_description: Look at the report database login the portal is given (read only)
options:
  host: {description: The database server., type: str, required: true}
  port: {description: Its port., type: int, default: 3309}
  database: {description: The database., type: str, required: true}
  user: {description: The account., type: str, required: true}
  password: {description: Its password., type: str, required: true}
  tls: {description: Use TLS and check the server's certificate., type: bool, default: false}
  ca_file: {description: The CA file the certificate is checked with., type: str, default: ''}
  connect_timeout: {description: Seconds to wait for the connection., type: int, default: 10}
author: site automation
'''

RETURN = r'''
ok: {description: The login worked., type: bool}
error: {description: Why not., type: str}
writes: {description: "The login has more than SELECT and SHOW VIEW (INSERT, UPDATE, DELETE, CREATE, ALL ...).", type: bool}
privileges: {description: The privileges its grants name., type: list}
ask_act_missing: {description: "Missing table privileges for Ask ACT history and logs.", type: list}
access_requests_missing: {description: "Missing table privileges for portal access requests.", type: list}
demands_publish_missing: {description: Missing table privileges for demand publishing., type: list}
demands_act_missing: {description: "Missing table privileges for ACT reviews and decisions.", type: list}
demands_alter: {description: "The login has ALTER (or ALL PRIVILEGES) on <database>.demands, <database>.*, or *.*.", type: bool}
insights: {description: Ticket insights status for the reader login., type: str}
ad_runs: {description: "The AD job's runs in ad_run (-1: the table is not there yet).", type: int}
'''

import re

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_report_db as db

READ = {"SELECT", "SHOW VIEW", "USAGE"}


def privileges(grants):
    """SHOW GRANTS lines -> the privileges they name (GRANT SELECT, SHOW VIEW ON `x`.* TO ... -> SELECT, SHOW VIEW)."""
    out = set()
    for g in grants:
        m = re.match(r"^GRANT (.+?) ON ", str(g or ""), re.I)
        if m:
            out |= set(p.strip().upper() for p in m.group(1).split(",") if p.strip())
    return sorted(out)


def _unquote_ident(ident):
    s = str(ident or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("`", '"', "'"):
        s = s[1:-1]
    return s.replace("\\_", "_")


def has_table_privilege(grants, database, table, privilege):
    """True when SHOW GRANTS lines include `privilege` (or ALL PRIVILEGES) covering `database`.`table`."""
    want_priv = str(privilege or "").strip().upper()
    want_db = str(database or "").strip().casefold()
    want_tbl = str(table or "").strip().casefold()
    if not want_priv or not want_tbl:
        return False
    for g in grants or ():
        m = re.match(r"^GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+", str(g or "").strip(), re.I)
        if not m:
            continue
        privs = {p.strip().upper() for p in m.group(1).split(",") if p.strip()}
        if want_priv not in privs and "ALL PRIVILEGES" not in privs and "ALL" not in privs:
            continue
        target = m.group(2).strip()
        if "." not in target:
            continue
        db_part, tbl_part = target.split(".", 1)
        db_clean = _unquote_ident(db_part).casefold()
        tbl_clean = _unquote_ident(tbl_part).casefold()
        db_ok = (db_clean == "*") or (want_db and db_clean == want_db)
        tbl_ok = (tbl_clean == "*") or (tbl_clean == want_tbl)
        if db_ok and tbl_ok:
            return True
    return False


def main():
    module = AnsibleModule(argument_spec=dict(db.ARGS), supports_check_mode=True)
    p = module.params
    res = {"changed": False, "ok": False, "error": "", "writes": False, "privileges": [], "demands_alter": False, "ad_runs": -1}
    res["insights"] = db.INSIGHTS_UNREADABLE
    if not db.HAS_PYMYSQL:
        res["error"] = db.NO_PYMYSQL
        module.exit_json(**res)
    conn = None
    try:
        # a read deadline too: a server that takes the connection but never answers is said, never a deploy that hangs
        conn, _tls = db.connect(dict(p, read_timeout=max(5, int(p.get("connect_timeout") or 10) * 2)))
        cur = conn.cursor()
        res["insights"] = db.insights_status(cur)
        cur.execute("SHOW GRANTS FOR CURRENT_USER()")
        grant_lines = [r[0] for r in cur.fetchall()]
        res["privileges"] = privileges(grant_lines)
        res["writes"] = any(x not in READ for x in res["privileges"])
        res["ask_act_missing"] = [
            privilege + " on " + table
            for table in ("ask_act_log", "ask_act_history")
            for privilege in ("SELECT", "CREATE", "INSERT", "UPDATE")
            if (privilege != "UPDATE" or table == "ask_act_history")
            and not has_table_privilege(grant_lines, p["database"], table, privilege)]
        res["access_requests_missing"] = [
            privilege + " on portal_access_requests"
            for privilege in ("SELECT", "CREATE", "INSERT", "UPDATE")
            if not has_table_privilege(grant_lines, p["database"], "portal_access_requests", privilege)]
        res["demands_publish_missing"] = [
            privilege + " on demand_publish" for privilege in ("SELECT", "CREATE", "INSERT", "UPDATE")
            if not has_table_privilege(grant_lines, p["database"], "demand_publish", privilege)]
        res["demands_act_missing"] = [
            privilege + " on " + table
            for table in ("demand_act_reviews", "demand_act_decisions")
            for privilege in ("SELECT", "CREATE", "INSERT", "DELETE", "UPDATE")
            if (privilege != "UPDATE" or table == "demand_act_reviews")
            and not has_table_privilege(grant_lines, p["database"], table, privilege)]
        res["demands_alter"] = has_table_privilege(grant_lines, p.get("database") or "", "demands", "ALTER")
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = 'ad_run'")
        if cur.fetchone() is not None:
            cur.execute("SELECT COUNT(*) FROM ad_run")
            res["ad_runs"] = int(cur.fetchone()[0])
        res["ok"] = True
    except Exception as e:      # noqa: BLE001 - said, never the deploy's failure
        res["error"] = db.explain(e, p)
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:       # noqa: BLE001
            pass
    module.exit_json(**res)


if __name__ == "__main__":
    main()
