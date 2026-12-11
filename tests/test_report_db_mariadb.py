#!/usr/bin/env python3
"""1.159.1: the report database on MariaDB 10.5 or newer as well as MySQL 8.4. tools/report-db-setup.sh picks the engine
from the image (or ENGINE=), then from the server's own VERSION(): MariaDB gets utf8mb4_unicode_ci, mysql_native_password,
MARIADB_ROOT_PASSWORD, the mariadb client and its health check; MySQL 8.4 stays as it was. The report writers' and the
portal's SQL holds nothing MariaDB 10.5 lacks (JSON_TABLE, utf8mb4_0900_*, ->>, the AS new upsert alias, CAST AS JSON),
and nodes_for_hosts finds an IPv6 address in any spelling without JSON_TABLE. The real servers: the *_db_test.sh runs
with their *_IMAGE(S) set to docker.io/library/mariadb:10.6 / :11. python3 tests/test_report_db_mariadb.py"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(REPO, "tools", "report-db-setup.sh")
sys.path[:0] = [os.path.join(REPO, "plugins", "module_utils"), HERE]

# a podman that runs nothing: images in $FAKE_IMAGES, labels from $FAKE_LABELS, the server says $FAKE_VERSION,
# the SQL sent to the client is kept in $FAKE_SQL
FAKE_PODMAN = r"""#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "--version "*) echo "podman version 5.2.0" ; exit 0 ;;
  "container exists") [ -n "$FAKE_CT" ]; exit $? ;;
  "ps -a") echo "$FAKE_CT" ; exit 0 ;;
  "image exists") grep -qxF "$3" "$FAKE_IMAGES"; exit $? ;;
  "image inspect") case "$*" in *range*) echo "$FAKE_USERKEYS" ;; *) echo "$FAKE_LABELS" ;; esac ; exit 0 ;;
  "exec -i") q=$(cat)
    case "$q" in
      *"FROM mysql.user"*) [ -z "$FAKE_USER_FAIL" ] || exit 1; echo "$FAKE_USER_STATE" ;;
      *) printf '%s\n' "$q" > "$FAKE_SQL" ;;
    esac
    exit 0 ;;
esac
case "$*" in
  *"command -v mariadb"*) echo "$FAKE_CLIENT" ;;
  *"SELECT VERSION()"*) echo "$FAKE_VERSION" ;;
  *"FROM mysql.user"*) echo "$FAKE_USER_STATE" ;;
esac
exit 0
"""


def read(p):
    with open(p) as f:
        return f.read()


class SetupOnMariaDB(unittest.TestCase):

    def run_script(self, images, **env):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        bindir = os.path.join(d, "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "podman"), "w") as f:
            f.write(FAKE_PODMAN)
        os.chmod(os.path.join(bindir, "podman"), 0o755)
        with open(os.path.join(d, "images"), "w") as f:
            f.write("".join(i + "\n" for i in images))
        e = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"], FAKE_LOG=os.path.join(d, "log"),
                 FAKE_IMAGES=os.path.join(d, "images"), FAKE_SQL=os.path.join(d, "sql"), ALLOW_NON_ROOT="1",
                 SKIP_SYSTEMD="1", SKIP_FIREWALL="1", PORT="1", DATA_DIR=os.path.join(d, "data"),
                 ENV_FILE=os.path.join(d, "report-db.env"), NAME="sa-test-db", FAKE_VERSION="8.4.3", FAKE_LABELS="{}",
                 FAKE_CLIENT="", FAKE_USER_STATE="")
        for k in ("IMAGE", "UPSTREAM", "PULL", "ENGINE"):
            e.pop(k, None)
        e.update(env)
        r = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=e, timeout=120, stdin=subprocess.DEVNULL)
        out = dict(log=read(e["FAKE_LOG"]) if os.path.exists(e["FAKE_LOG"]) else "",
                   sql=read(e["FAKE_SQL"]) if os.path.exists(e["FAKE_SQL"]) else "",
                   ct_env=read(os.path.join(d, "report-db.container.env")) if os.path.exists(os.path.join(d, "report-db.container.env")) else "")
        return r, out

    def test_mysql_unchanged(self):
        r, o = self.run_script(["localhost/mysql:8.4"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("COLLATE utf8mb4_0900_ai_ci;", o["sql"])
        self.assertIn("IDENTIFIED BY '", o["sql"])
        self.assertNotIn("mysql_native_password", o["sql"])
        self.assertTrue(o["ct_env"].startswith("MYSQL_ROOT_PASSWORD="))
        self.assertIn("--health-cmd mysqladmin ping -h 127.0.0.1 --silent", o["log"])
        self.assertRegex(o["log"], r"(?m)^exec -i -e MYSQL_PWD sa-test-db mysql -uroot$")
        self.assertIn("ok: MySQL 8.4.3", r.stdout)

    def test_mariadb_from_the_name(self):
        r, o = self.run_script(["localhost/mariadb:10.11"], IMAGE="localhost/mariadb:10.11", FAKE_CLIENT="/usr/bin/mariadb",
                               FAKE_VERSION="10.11.9-MariaDB-ubu2204")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("COLLATE utf8mb4_unicode_ci;", o["sql"])
        self.assertNotIn("0900", o["sql"])
        for acct in ("report_writer", "report_reader"):
            self.assertRegex(o["sql"], r"CREATE USER IF NOT EXISTS '%s'@'%%' IDENTIFIED VIA mysql_native_password USING "
                                       r"PASSWORD\('[A-Za-z0-9]+'\);" % acct)
            self.assertIn("%s: made" % acct, r.stdout)
        self.assertNotIn("ALTER USER", o["sql"])                       # new accounts: the password set at CREATE
        # both names: older 10.5.x images read only MYSQL_ROOT_PASSWORD (gate P1)
        self.assertRegex(o["ct_env"], r"^MARIADB_ROOT_PASSWORD=(\w+)\nMYSQL_ROOT_PASSWORD=\1\n$")
        self.assertNotIn("healthcheck.sh", o["log"])                   # a ping, no login of its own (gate P2)
        self.assertIn("--health-cmd mariadb-admin ping -h 127.0.0.1 --silent", o["log"])
        self.assertRegex(o["log"], r"(?m)^exec -i -e MYSQL_PWD sa-test-db /usr/bin/mariadb -uroot$")
        self.assertIn("ok: MariaDB 10.11.9 (client /usr/bin/mariadb)", r.stdout)
        self.assertIn("engine:    MariaDB 10.11.9", r.stdout)

    def test_mariadb_without_its_client_name_uses_mysql(self):
        r, o = self.run_script(["localhost/mariadb:10.5"], IMAGE="localhost/mariadb:10.5", FAKE_CLIENT="/usr/bin/mysql",
                               FAKE_VERSION="10.5.27-MariaDB")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(o["log"], r"(?m)^exec -i -e MYSQL_PWD sa-test-db /usr/bin/mysql -uroot$")
        self.assertIn("ok: MariaDB 10.5.27", r.stdout)

    def test_a_renamed_image_by_its_labels(self):
        r, o = self.run_script(["localhost/reportdb:1"], IMAGE="localhost/reportdb:1", FAKE_CLIENT="/usr/bin/mariadb",
                               FAKE_LABELS='{"org.opencontainers.image.title":"MariaDB Database"}', FAKE_VERSION="11.4.4-MariaDB")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("COLLATE utf8mb4_unicode_ci;", o["sql"])

    def test_the_server_wins_over_the_name(self):
        r, o = self.run_script(["localhost/reportdb:1"], IMAGE="localhost/reportdb:1", FAKE_VERSION="10.6.20-MariaDB")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the server is mariadb, not mysql", r.stdout)
        self.assertIn("COLLATE utf8mb4_unicode_ci;", o["sql"])
        self.assertIn("MYSQL_ROOT_PASSWORD=", o["ct_env"])
        self.assertTrue(o["ct_env"].startswith("MARIADB_ROOT_PASSWORD="))

    def test_engine_given(self):
        r, o = self.run_script(["localhost/reportdb:1"], IMAGE="localhost/reportdb:1", ENGINE="mariadb",
                               FAKE_VERSION="10.6.20-MariaDB")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("the server is", r.stdout)
        r, o = self.run_script([], ENGINE="oracle")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ENGINE=oracle - mysql or mariadb", r.stderr)

    def test_older_than_10_5_stops(self):
        r, o = self.run_script(["localhost/mariadb:10.4"], IMAGE="localhost/mariadb:10.4", FAKE_VERSION="10.4.34-MariaDB")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("MariaDB 10.4.34 is older than 10.5", r.stderr)
        self.assertEqual(o["sql"], "")

    def test_missing_mariadb_image_names_its_upstream(self):
        r, o = self.run_script([], IMAGE="registry.enclave-a.example.mil/mariadb:10.11")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("podman pull docker.io/library/mariadb:10.11", r.stderr)
        self.assertIn("podman save -o mariadb-10.11.tar docker.io/library/mariadb:10.11", r.stderr)
        self.assertIn("podman tag docker.io/library/mariadb:10.11 registry.enclave-a.example.mil/mariadb:10.11", r.stderr)
        self.assertNotIn("mysql", r.stderr)

    def test_rerun_mariadb_password_only_when_it_differs(self):
        for state, alter in (("mysql_native_password same", False), ("mysql_native_password diff", True),
                             ("ed25519 diff", True)):
            r, o = self.run_script(["localhost/mariadb:11"], IMAGE="localhost/mariadb:11", FAKE_CLIENT="/usr/bin/mariadb",
                                   FAKE_VERSION="11.8.9-MariaDB", FAKE_USER_STATE=state)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual("ALTER USER 'report_writer'@'%' IDENTIFIED VIA mysql_native_password" in o["sql"], alter, state)

    def test_rerun_mysql_keeps_the_password(self):
        r, o = self.run_script(["localhost/mysql:8.4"], FAKE_USER_STATE="caching_sha2_password")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ALTER USER", o["sql"])
        self.assertIn("report_writer: there - its password kept as it is", r.stdout)

    def test_red_hat_images_stop_before_any_change(self):
        for img, keys in (("registry.redhat.io/rhel9/mariadb-105:1", " "),
                          ("localhost/reportdb:1", "27 com.redhat.component name "),
                          ("localhost/reportdb:2", " com.redhat.component "),
                          ("localhost/reportdb:3", "27 "),
                          ("quay.io/sclorg/mysql-80-c9s", " ")):
            r, o = self.run_script([img], IMAGE=img, FAKE_USERKEYS=keys)
            self.assertNotEqual(r.returncode, 0, img)
            self.assertIn("SA-REPORTDB-01", r.stderr)
            self.assertIn("docker.io/library/mysql:8.4, mysql:8.0 or mariadb:10.5 or newer", r.stderr)
            self.assertNotRegex(o["log"], r"(?m)^(run|exec|stop|rm) ", img)
            self.assertEqual(o["ct_env"], "")

    def test_official_image_under_any_local_name(self):
        # re-gate P2: a local copy named like an sclorg image is not refused by its name alone
        r, o = self.run_script(["localhost/mysql-84:mirror"], IMAGE="localhost/mysql-84:mirror", FAKE_LABELS="{}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("SA-REPORTDB-01", r.stderr)
        r, o = self.run_script(["localhost/rhel-mirror-mysql:8.4"], IMAGE="localhost/rhel-mirror-mysql:8.4", FAKE_LABELS="{}")
        self.assertEqual(r.returncode, 0, r.stderr)                                    # re-gate 2: "rhel" in a local name alone
        self.assertNotIn("SA-REPORTDB-01", r.stderr)
        for img in ("localhost/sclorg-mirror/mysql:8.4", "registry.example.mil/rhel9/mysql:8.4",
                    "localhost/com.redhat.component/mysql:8.4"):   # re-gate 3/4: names alone never; re-gate 5: a label value never
            r, o = self.run_script([img], IMAGE=img, FAKE_LABELS="{}", FAKE_USERKEYS=" description ")
            self.assertEqual(r.returncode, 0, img + r.stderr)
            self.assertNotIn("SA-REPORTDB-01", r.stderr)

    def test_no_password_on_a_command_line(self):
        # re-gate P2: root's and the accounts' passwords reach the client by name or stdin, never as an argument
        r, o = self.run_script(["localhost/mariadb:11"], IMAGE="localhost/mariadb:11", FAKE_CLIENT="/usr/bin/mariadb",
                               FAKE_VERSION="11.8.9-MariaDB", FAKE_USER_STATE="mysql_native_password diff")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("MYSQL_PWD=", o["log"])
        self.assertNotIn("PASSWORD(", o["log"])

    def test_failed_account_lookup_stops(self):
        # re-gate P2: a lookup that fails is never taken as "no account yet"
        r, o = self.run_script(["localhost/mariadb:11"], IMAGE="localhost/mariadb:11", FAKE_CLIENT="/usr/bin/mariadb",
                               FAKE_VERSION="11.8.9-MariaDB", FAKE_USER_FAIL="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SA-REPORTDB-02", r.stderr)
        self.assertNotIn("report_writer: made", r.stdout)
        self.assertEqual(o["sql"], "")

    def test_neutral_name_rerun_inspects_and_probes(self):
        # an existing container on a neutrally named MariaDB 11 image: inspected, the mariadb client found (gate P2)
        r, o = self.run_script([], FAKE_CT="localhost/reportdb:1", FAKE_LABELS='{"org.opencontainers.image.title":"MariaDB"}',
                               FAKE_CLIENT="/usr/bin/mariadb", FAKE_VERSION="11.8.9-MariaDB")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("image inspect", o["log"])
        self.assertNotIn("the server is", r.stdout)
        self.assertRegex(o["log"], r"(?m)^exec -i -e MYSQL_PWD sa-test-db /usr/bin/mariadb -uroot$")

    def test_mysql_8_0(self):
        r, o = self.run_script(["localhost/mysql:8.0"], IMAGE="localhost/mysql:8.0", FAKE_VERSION="8.0.40")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("COLLATE utf8mb4_0900_ai_ci;", o["sql"])
        self.assertIn("ok: MySQL 8.0.40", r.stdout)
        r, o = self.run_script([], IMAGE="localhost/mysql:8.0")
        self.assertIn("podman pull docker.io/library/mysql:8.0", r.stderr)
        self.assertIn("podman tag docker.io/library/mysql:8.0 localhost/mysql:8.0", r.stderr)

    def test_an_existing_container_keeps_its_engine(self):
        r, o = self.run_script([], FAKE_CT="docker.io/library/mariadb:11", FAKE_VERSION="11.8.9-MariaDB-ubu2404")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("the server is", r.stdout)
        self.assertIn("COLLATE utf8mb4_unicode_ci;", o["sql"])


# every file whose SQL runs on the report database: the writers, their "make the tables" paths and the portal's readers
REPORT_DB_CODE = (
    ["plugins/module_utils/" + f for f in ("site_report_db.py", "site_swis_db.py", "site_act_cache.py", "site_vm_placement.py",
                                          "site_outage_context.py", "site_host_swis.py", "site_ad_swis.py")]
    + ["roles/%s/library/%s" % rf for rf in (
        ("ad_report", "site_ad_db.py"), ("ad_report", "site_ad_repl_db.py"), ("netmap_report", "site_netmap_db.py"),
        ("ontap_report", "site_ontap_capacity_db.py"), ("ontap_report", "site_ontap_live_db.py"),
        ("podman_inventory", "site_podman_db.py"),
        ("servicenow", "site_servicenow_demand_sync.py"),
        ("servicenow_insights", "site_insights_db.py"), ("stigman_ckl_import", "site_stig_scorecard_db.py"),
        ("vmware_vm", "site_vm_heat_db.py"), ("vmware_vm", "site_vm_watch_email_db.py"),
        ("solarwinds_snapshot", "site_swis_snapshot.py"), ("site_portal_stack", "site_portal_db_check.py"))]
    + ["roles/site_portal_stack/files/" + f for f in sorted(os.listdir(os.path.join(REPO, "roles/site_portal_stack/files")))
       if f.endswith(".py")]
    + ["tools/report-db-setup.sh"])

# what MariaDB 10.5 does not have (MySQL 8 only, or MariaDB 10.6+ / 11.4.5+)
HAZARDS = (
    (r"\bJSON_TABLE\s*\(", "JSON_TABLE (MariaDB 10.6+)"),
    (r"utf8mb4_0900_\w+", "a utf8mb4_0900 collation (MariaDB 11.4.5+)"),
    (r"->>?\s*'\$", "the -> / ->> JSON operators (MySQL only)"),
    (r"\bCAST\s*\([^)]*\bAS\s+JSON\s*\)", "CAST AS JSON (MySQL only)"),
    (r"\)\s+AS\s+`?new`?\s+ON\s+DUPLICATE", "the AS new upsert alias (MySQL 8.0.19+)"),
    (r"\bMEMBER\s+OF\s*\(", "MEMBER OF (MySQL only)"),
    (r"\bJSON_OVERLAPS\b", "JSON_OVERLAPS (MariaDB 10.9+)"),
    (r"\bREGEXP_LIKE\b", "REGEXP_LIKE (MySQL only)"),
    (r"\bLATERAL\b", "LATERAL (MySQL only)"),
    (r"\bSKIP\s+LOCKED\b", "SKIP LOCKED (MariaDB 10.6+)"),
    (r"\bEXCEPT\s+(ALL\s+)?SELECT\b|\bINTERSECT\b", "EXCEPT / INTERSECT"),
    (r"\bINDEX\s*\(\s*\(", "a functional index (MySQL only)"),
)


class ReportSqlOnMariaDB105(unittest.TestCase):

    def test_no_mysql_only_sql(self):
        for rel in REPORT_DB_CODE:
            text = read(os.path.join(REPO, rel))
            if rel.endswith("report-db-setup.sh"):    # the MySQL branch keeps MySQL 8.4's own collation
                text = text.replace("COLLATION=utf8mb4_0900_ai_ci", "")
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
            for pattern, what in HAZARDS:
                for m in re.finditer(pattern, code, re.I):
                    if rel.endswith("zta_tracker.py") and "INTERSECT" in m.group(0).upper():
                        continue
                    self.fail("%s: %s - %r" % (rel, what, code[max(0, m.start() - 60):m.end() + 20]))

    def test_the_list_is_whole(self):
        # a new writer under roles/*/library with its own CREATE TABLE is added to REPORT_DB_CODE
        for root, _dirs, files in os.walk(os.path.join(REPO, "roles")):
            if not root.endswith("library"):
                continue
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), REPO)
                if f.endswith(".py") and "CREATE TABLE" in read(os.path.join(root, f)) and "servicenow_clone" not in rel:
                    self.assertIn(rel, REPORT_DB_CODE)


class IPv6WithoutJsonTable(unittest.TestCase):

    def test_any_spelling_found(self):
        import site_swis_db as sd
        from test_solarwinds_snapshot import FakeConn

        def answer(sql, args):
            if "ips LIKE %s" in sql and sql.startswith("SELECT node_id, ips"):
                return [("node_id",), ("ips",)], [(5, '["192.0.2.5", "2001:db8:0:0::99"]'), (6, '["2001:db8::98"]'),
                                                  (7, "not json"), (8, None)]
            return [], []
        conn = FakeConn(answer)
        sd.nodes_for_hosts(conn, 7, [], [], ["2001:db8::99"])
        (first, a1), (main, a2) = conn.sql
        self.assertEqual(a1, (7, "%:%"))
        self.assertNotIn("JSON_TABLE", main)
        self.assertIn("node_id IN (%s)", main)
        self.assertEqual(a2, [7, "2001:db8::99", "2001:db8::99", 5])       # LOWER(ip) IN, INET6_ATON, node_id: no per-IPv6 LIKE (gate P2)
        self.assertEqual(main.count("ips LIKE"), 0)

    def test_ipv4_keeps_its_like(self):
        import site_swis_db as sd
        from test_solarwinds_snapshot import FakeConn
        conn = FakeConn(lambda sql, args: ([], []))
        sd.nodes_for_hosts(conn, 7, [], [], ["192.0.2.5"])
        [(sql, args)] = conn.sql
        self.assertIn("ips LIKE %s", sql)
        self.assertEqual(args, [7, "192.0.2.5", '%"192.0.2.5"%'])

    def test_no_match_no_clause(self):
        import site_swis_db as sd
        from test_solarwinds_snapshot import FakeConn
        conn = FakeConn(lambda sql, args: ([], []))
        sd.nodes_for_hosts(conn, 7, [], [], ["2001:db8::99"])
        self.assertNotIn("node_id IN", conn.sql[-1][0])


class CheckSaysTheEngine(unittest.TestCase):

    def test_mariadb_and_mysql(self):
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        import servicenow_insights_history as h
        res = {"ok": True, "version": "10.6.28-MariaDB-ubu2204", "tls": "none",
               "account": {"name": "report_reader@%", "can_write": False}, "objects": {"present": [], "missing": []}}
        self.assertIn("reached - MariaDB 10.6.28, TLS none", h.servicenow_insights_db_check_lines(res, "db:3309/x")[0])
        res["version"] = "8.0.40"
        self.assertIn("reached - MySQL 8.0.40, TLS none", h.servicenow_insights_db_check_lines(res, "db:3309/x")[0])


if __name__ == "__main__":
    unittest.main()
