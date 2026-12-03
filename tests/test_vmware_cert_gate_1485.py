#!/usr/bin/env python3
"""Regressions for the VMware certificate request and install release gate."""
import errno
import hashlib
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

from test_vmware_cert_targeted import REPO, NS, _Host, _Task, _load_mod, _make_pki, site_mail, vcert, vci, vdir, vverify

ROOT = pathlib.Path(REPO)
vf = _load_mod("vmware_cert_filters", ROOT / "plugins/filter/vmware_cert_filters.py")
TASKS = ROOT / "roles/vmware_vm/tasks"
HOST = "esx01.example.mil"
VCENTER = "vc01.example.mil"
TARGET = dict(name=HOST, host=HOST, kind="esxi", vcenter=VCENTER, id="esxi:esx01", old_sha256="ab" * 32)


class PendingRequestsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = vdir.LocalFolder(self.temp.name)
        self.csr = _make_pki()["csr_pem"]

    def test_e_pending_record_is_written_before_maintenance_entry(self):
        tasks = yaml.safe_load((TASKS / "cert_request.yml").read_text())
        block = next(t["block"] for t in tasks if "reserve pending requests and deliver" in t["name"])
        begin = next(i for i, t in enumerate(block) if t.get("vars", {}).get("_vcp_action") == "begin")
        enter = next(i for i, t in enumerate(block) if t.get("site_vmware_certs", {}).get("action") == "maintenance_enter")
        self.assertLess(begin, enter)
        self.assertEqual(block[begin]["ansible.builtin.include_tasks"], "cert_pending_update.yml")
        self.assertEqual(block[begin]["vars"]["_vcp_records"], "{{ _vcert_todo }}")
        csr_tasks = yaml.safe_load((TASKS / "cert_pending_csr.yml").read_text())
        self.assertFalse(any(t.get("vars", {}).get("_vcp_action") == "begin" for t in csr_tasks))

    def test_01_exclusive_ledger_survives_email_only_or_output_switch(self):
        first, = vdir.reserve_requests(self.folder, [TARGET])
        self.assertTrue(first["generate"])
        same_host = dict(TARGET, id="scheduled", vcenter="192.0.2.10")
        for replace in (False, True):
            raced, = vdir.reserve_requests(self.folder, [same_host], replace=replace)
            self.assertNotIn("generate", raced)
        vdir.begin_requests(self.folder, [first])
        vdir.update_requests(self.folder, [dict(first, csr=self.csr)], "save")
        vdir.update_requests(self.folder, [first], "release")
        second, = vdir.reserve_requests(self.folder, [same_host])
        self.assertNotIn("generate", second)
        self.assertEqual(second["pending"]["csr"], self.csr)
        vdir.update_requests(self.folder, [second], "release")
        forced, = vdir.reserve_requests(self.folder, [same_host], replace=True)
        self.assertTrue(forced["generate"])
        self.assertIn("include_tasks: cert_pending.yml", (TASKS / "cert_request.yml").read_text())
        self.assertNotIn("cert_pending.yml", (TASKS / "cert_renew.yml").read_text())   # renewal keeps its 1.148.4 path
        # smbprotocol raises its own OSError subclass for the losing SMB mkdir.
        class SMBError(OSError):
            errno = errno.EEXIST

        smb = vdir.SmbFolder.__new__(vdir.SmbFolder)
        smb.root, smb.kw = "//fileserver.example.mil/pki", {}
        smb.smb = NS(mkdir=Mock(side_effect=SMBError()))
        self.assertFalse(smb.mkdir("lock"))

    def test_02_interrupted_and_malformed_records_block_generation(self):
        original_write = self.folder.write

        def fail_csr(path, data):
            if path.endswith(".csr"):
                raise vdir.DirFail("SA-VMCERT-09", "write failed")
            original_write(path, data)

        with patch.object(self.folder, "write", side_effect=fail_csr):
            with self.assertRaises(vdir.DirFail):
                vdir.write_requests(self.folder, [dict(TARGET, csr=self.csr)])
        pending, _ = vdir.check_pending(self.folder, [TARGET])
        self.assertIn(HOST, pending)
        self.assertNotIn("csr", pending[HOST])
        original_write(HOST + "/request.json", "{")
        original_write(HOST + "/previous.csr", self.csr)
        pending, _ = vdir.check_pending(self.folder, [TARGET])
        self.assertIn(HOST, pending)
        self.assertNotIn("csr", pending[HOST])
        self.folder.remove(HOST + "/request.json")
        self.assertIn(HOST, vdir.check_pending(self.folder, [TARGET])[0])

    def test_grouped_order_persists_ritm_for_each_verified_pending_csr(self):
        names = [HOST, "esx02.example.mil", "esx03.example.mil"]
        targets = [dict(TARGET, name=name, host=name, id=name) for name in names]
        rows = vdir.reserve_requests(self.folder, targets)
        csrs = [dict(target, csr=self.csr.rstrip()) for target in targets]
        vdir.update_requests(self.folder, vf.vmware_cert_delivery_records(rows, csrs), "save")
        csrs = [dict(target, csr=self.csr) for target in targets]
        receipt = dict(url="https://sn.example.mil", sys_id="original", number="RITM01", attachment="delivered")
        ritms = {name: dict(receipt, attachment="missing" if name == names[-1] else "delivered") for name in names}
        vdir.update_requests(self.folder, vf.vmware_cert_delivery_records(rows, csrs, ritms=ritms), "delivered")
        vdir.update_requests(self.folder, rows, "release")

        retries = vdir.reserve_requests(self.folder, targets)
        for retry in retries:
            self.assertNotIn("generate", retry)
            self.assertEqual(retry["pending"]["ritm"], "RITM01")
        result = vf.vmware_cert_csr_result(targets, csrs, {
            "connected": True, "reserved_pending": vf.vmware_cert_pending_by_id(retries),
        })
        self.assertEqual({c["host"]: c["pending_receipt"] for c in result["certs"]}, ritms)

    def test_new_csr_with_catalog_off_keeps_earlier_request_separate(self):
        old = dict(TARGET, csr=self.csr, ritm="RITM01")
        vdir.write_requests(self.folder, [old])
        previous = vdir.pending_entry(self.folder, HOST, TARGET)
        reserved, = vdir.reserve_requests(self.folder, [dict(TARGET, external_pending=previous)], replace=True)
        self.assertEqual(reserved["earlier_ritm"], "RITM01")
        fresh = _make_pki()["csr_pem"]
        plan = {"due": [TARGET], "certs": [TARGET]}
        for connected in (True, False):
            tickets = {TARGET["id"]: "RITM01"} if connected else {}
            opts = dict(connected=connected, catalog_off=True, tickets=tickets, has_output=True,
                        earlier_ritms={} if connected else {TARGET["id"]: reserved["earlier_ritm"]})
            result = vf.vmware_cert_csr_result([TARGET], [dict(TARGET, csr=fresh)], opts)
            row, = result["certs"]
            detail = f"remove {HOST}'s older CSR from RITM01 (other hosts on that RITM stay valid)"
            note = f"replaced {HOST}'s pending CSR - " + detail
            dry = vf.vmware_cert_csr_result([TARGET], [], dict(opts, check_mode=True))
            self.assertEqual(dry["certs"][0]["earlier_request_note"], f"would replace {HOST}'s pending CSR - after replacement, " + detail)
            self.assertEqual(row["earlier_request_note"], note)
            self.assertNotIn("pending_ritm", row)
            report = vf.vmware_cert_report(plan, result, [], {}, dict(tickets=tickets, request_ritms={}))
            cells, = report["sections"][0]["rows"]
            self.assertEqual(cells[4], "-")
            self.assertIn(note, cells[5])
            email = vf.vmware_cert_csr_email_doc(result)
            self.assertEqual(email["sections"][0]["rows"][0][7], "-")
            self.assertIn(note, email["sections"][1]["lines"][0])
            written, = vdir.write_requests(self.folder, [dict(TARGET, csr=fresh, ritm="-", earlier_request_note=note)], replace=True)
            self.assertEqual((written["request"]["ritm"], written["request"]["earlier_request_note"]), ("-", note))

    def test_reorder_updates_directory_receipt_for_same_csr(self):
        record = dict(TARGET, csr=self.csr, ritm="RITM01")
        vdir.write_requests(self.folder, [record])
        receipt, = vdir.write_requests(self.folder, [dict(record, ritm="RITM02")])
        self.assertEqual(receipt["status"], "written")
        again, = vdir.write_requests(self.folder, [dict(record, ritm="")])
        self.assertEqual(again["status"], "exists")
        self.assertEqual(again["request"]["ritm"], "RITM02")

    def test_03_ambiguous_short_name_includes_matches_and_unread_hosts(self):
        east = dict(TARGET, name="esx01.east.example.mil")
        west = dict(TARGET, name="esx01.west.example.mil", why="not connected", connection="disconnected")
        with self.assertRaisesRegex(Exception, r"SA-VMCERT-20.*esx01.east.example.mil.*esx01.west.example.mil"):
            vf.vmware_cert_targets([east], ["esx01"], [west])
        self.assertEqual(vf.vmware_cert_targets([east], [east["name"]], [west]), [east])

    def test_07_job_local_and_missing_mount_are_refused(self):
        root = "1 0 0:1 / / rw - overlay overlay rw"
        mounted = "2 1 0:2 /pki /shared rw - xfs /dev/disk rw"
        ephemeral = "3 2 0:3 / /shared/job rw - tmpfs tmpfs rw"
        for path, mounts in (("/tmp/pki", [root, mounted]), ("/shared/pki", [root]), ("/shared/job", [root, mounted, ephemeral])):
            with self.assertRaises(vdir.DirFail) as caught:
                vdir.require_persistent(vdir.LocalFolder(path), mounts)
            self.assertEqual(caught.exception.code, "SA-VMCERT-21")
        vdir.require_persistent(vdir.LocalFolder("/shared/pki"), [root, mounted])

    def test_08_probe_checks_resolved_host_subfolder(self):
        sub = pathlib.Path(self.temp.name) / HOST
        sub.mkdir(mode=0o555)
        with self.assertRaises(vdir.DirFail):
            vdir.check_access(self.folder, [TARGET])
        sub.chmod(0o755)
        vdir.check_access(self.folder, [TARGET])
        self.assertEqual(list(sub.iterdir()), [])
        vdir.check_access(self.folder, [dict(TARGET, host="esx02.example.mil")])
        self.assertFalse((sub.parent / "esx02.example.mil").exists())

    def test_09_probe_rejects_envelope_and_resets_without_data(self):
        for sender_code, receiver_code in ((550, 250), (250, 550), (250, 251)):
            smtp = Mock()
            smtp.mail.return_value = (sender_code, b"sender")
            smtp.rcpt.return_value = (receiver_code, b"recipient")
            if 550 in (sender_code, receiver_code):
                with self.assertRaises(site_mail.smtplib.SMTPException):
                    site_mail.probe_envelope(smtp, "PKI <pki@example.mil>", ["ops@example.mil"])
            else:
                site_mail.probe_envelope(smtp, "PKI <pki@example.mil>", ["ops@example.mil"])
            smtp.mail.assert_called_once_with("pki@example.mil")
            smtp.rset.assert_called_once_with()
            smtp.data.assert_not_called()
        tasks = yaml.safe_load((TASKS / "cert_request.yml").read_text())
        delivery = next(t for t in tasks if "reserve pending requests and deliver" in t["name"])
        self.assertTrue(any("cert_request_email.yml" == t.get("ansible.builtin.include_tasks") for t in delivery["block"]))
        exit_task = delivery["always"][0]["block"][0]
        self.assertEqual(exit_task["site_vmware_certs"]["action"], "maintenance_exit")
        self.assertIn("'entered'", exit_task["vars"]["_vcr_exit_items"])

    def test_10_partial_delivery_reuses_verified_csr_and_skips_completed_outputs(self):
        first, = vdir.reserve_requests(self.folder, [TARGET])
        vdir.begin_requests(self.folder, [first])
        record = dict(first, csr=self.csr)
        vdir.update_requests(self.folder, [record], "save")
        vdir.update_requests(self.folder, [dict(record, deliveries=["email:ops@example.mil"])], "delivered")
        vdir.update_requests(self.folder, [first], "release")
        retry, = vdir.reserve_requests(self.folder, [TARGET])
        meta = vverify.csr_meta(self.csr)
        verified = dict(TARGET, csr=self.csr, csr_subject=meta["subject"], csr_names=meta["sans"])
        result = vf.vmware_cert_csr_result(
            [dict(TARGET, renew="csr")], [verified], {"connected": True, "reserved_pending": vf.vmware_cert_pending_by_id([retry])}
        )
        cert, = result["certs"]
        self.assertEqual(cert["status"], "made")
        self.assertEqual(cert["csr"], self.csr)
        self.assertEqual(vdir.write_requests(self.folder, [dict(TARGET, csr=cert["csr"])])[0]["status"], "written")
        self.assertEqual(vdir.write_requests(self.folder, [dict(TARGET, csr=cert["csr"])])[0]["status"], "exists")
        group, = vf.vmware_cert_email_deliveries([cert], ["ops@example.mil", "pki@example.mil"])
        self.assertEqual(group, {"recipients": ["pki@example.mil"], "certs": [cert]})
        self.assertNotIn("generate", retry)
        # Replacing a file's contents while leaving its original metadata must not replay it.
        vdir.write_requests(self.folder, [dict(TARGET, csr=self.csr)])
        self.folder.write(HOST + "/" + HOST + ".csr", _make_pki()["csr_pem"])
        self.assertNotIn("csr", vdir.check_pending(self.folder, [TARGET])[0][HOST])
        # A legacy catalog delivery can also restore a missing directory output.
        second_target = dict(TARGET, id="esxi:esx02", host="esx02.example.mil", name="esx02.example.mil")
        digest = hashlib.sha256(self.csr.encode("utf-8")).hexdigest()
        ref = dict(id=second_target["id"], text="RITM0012345", number="RITM0012345",
                   file_name="ESX02.EXAMPLE.MIL-%s-EXP20271201.PEM" % digest[:8].upper())
        response = dict(item=ref, status=200, content=self.csr)
        restored, = vf.vmware_cert_pending_inputs([second_target], [], {second_target["id"]: ref["text"]}, [response])
        row, = vdir.reserve_requests(self.folder, [restored])
        self.assertNotIn("generate", row)
        self.assertEqual(row["pending"]["csr"], self.csr)
        self.assertEqual(row["pending"]["ritm"], "RITM0012345")
        unreadable, = vf.vmware_cert_pending_inputs(
            [second_target], [], {}, [dict(response, item=dict(ref, number="sc_req_item unknown"))]
        )
        self.assertEqual(unreadable["external_pending"]["ritm"], "")
        tampered, = vf.vmware_cert_pending_inputs(
            [second_target], [], {second_target["id"]: ref["text"]}, [dict(response, content="wrong")]
        )
        self.assertNotIn("csr", tampered["external_pending"])


class InstallGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pki = _make_pki()

    def setUp(self):
        self.h = _Host(maint=True)
        self.item = dict(TARGET, maintenance="entered", cert=vverify.describe_cert(self.pki["leaf"]),
                         chain=[vverify.describe_cert(self.pki[n]) for n in ("inter", "root")],
                         directory_source=True)
        self.auth = Mock(return_value=[True])
        self.content = NS(authorizationManager=NS(HasPrivilegeOnEntity=self.auth),
                          sessionManager=NS(currentSession=NS(key="test-session")))
        self.facts = NS(hosts={HOST: self.h}, name=VCENTER, error="", mode="custom", roots={}, roots_error="",
                        timeout=5, validate_certs=True, si=NS(RetrieveContent=lambda: self.content))

    def test_a_completed_install_leaves_operator_maintenance_in_place(self):
        self.h.config.certificate = self.pki["leaf_pem"].encode("ascii")
        item = dict(self.item, maintenance="exited")
        for record in (item, {k: v for k, v in item.items() if k != "maintenance"}):
            tls = Mock(return_value=self.pki["leaf_der"])
            plan = vci.plan_one(record, self.facts, True, 5, tls=tls, bundle_cas=[self.pki["root"]], exit_maintenance=True)
            self.assertEqual(plan["status"], "installed already", plan)
            self.auth.assert_not_called()
            tls.assert_called_once()
            out = vci.install_esxi(dict(plan, status="ready"), self.facts, 1, False, exit_maintenance=True, tls=tls)
            self.assertEqual(out["status"], "installed", out)
            self.assertEqual(self.h.exit_calls, [])
            self.assertTrue(self.h.runtime.inMaintenanceMode)

    def test_b_directory_install_with_trust_disabled_does_not_publish_chain(self):
        self.h.configManager.certificateManager.InstallServerCertificate = Mock(
            side_effect=lambda cert: setattr(self.h.config, "certificate", cert.encode("ascii")))
        plan = vci.plan_one(self.item, self.facts, False, 5, bundle_cas=[self.pki["root"]])
        self.assertEqual(plan["status"], "ready", plan)
        with patch.object(vci, "Api") as api:
            out = vci.install_esxi(plan, self.facts, 1, False, tls=lambda *args: b"old certificate")
        self.assertEqual(out["status"], "installed", out)
        self.assertFalse(plan["add_chain"])
        api.assert_not_called()

    def test_c_new_expiry_without_fingerprint_resumes_after_matching_tls(self):
        self.h.config.certificate = None
        cm = self.h.configManager.certificateManager
        cm.certificateInfo = NS(notAfter=self.pki["leaf"].not_valid_after_utc, issuer="", subject="")
        cm.InstallServerCertificate = Mock()
        item = dict(self.item, old={"expires": "2020-01-01"})
        tls = Mock(return_value=self.pki["leaf_der"])
        plan = vci.plan_one(item, self.facts, True, 5, tls=tls, bundle_cas=[self.pki["root"]], exit_maintenance=True)
        self.assertEqual(plan["status"], "ready", plan)
        self.assertTrue(plan["resume"])
        tls.assert_called_once()
        out = vci.install_esxi(plan, self.facts, 1, False, exit_maintenance=True, tls=tls)
        self.assertEqual((out["status"], out["maintenance"]), ("installed", "exited"), out)
        self.assertTrue(any(v.startswith("TLS port") for v in out["verified"]))
        cm.InstallServerCertificate.assert_not_called()

    def test_a2_fresh_install_from_the_workflow_still_exits_maintenance(self):
        """re-gate 2: workflow items carry no maintenance field; a fresh install with exit on must still leave maintenance"""
        record = {k: v for k, v in self.item.items() if k != "maintenance"}
        plan = vci.plan_one(record, self.facts, True, 5, bundle_cas=[self.pki["root"]], exit_maintenance=True)
        self.assertFalse(plan.get("resume"), plan)
        self.assertTrue(plan["exit_maintenance"], plan)
        self.h.configManager.certificateManager.InstallServerCertificate = Mock(
            side_effect=lambda cert: setattr(self.h.config, "certificate", cert.encode("ascii")))
        out = vci.install_esxi(dict(plan, status="ready"), self.facts, 1, False, exit_maintenance=True,
                               maintenance_timeout=0, tls=Mock(return_value=self.pki["leaf_der"]))
        self.assertEqual((out["status"], out["maintenance"]), ("installed", "exited"), out)

    def test_d_optional_quarantine_field_allows_both_exit_paths(self):
        self.h.config.certificate = self.pki["leaf_pem"].encode("ascii")
        for missing in (True, False):
            self.h.runtime.inQuarantineMode = None
            if missing:
                del self.h.runtime.inQuarantineMode
            self.h.runtime.inMaintenanceMode = True
            self.assertEqual(vcert.exit_maintenance_one(self.h, timeout=0)["status"], "exited")
            self.h.runtime.inMaintenanceMode = True
            tls = Mock(return_value=self.pki["leaf_der"])
            out = vci.install_esxi(self.item, self.facts, 1, False, exit_maintenance=True,
                                   maintenance_timeout=0, tls=tls)
            self.assertEqual((out["status"], out["maintenance"]), ("installed", "exited"), out)

    def test_04_installed_retry_checks_tls_and_exits_without_reinstall(self):
        self.h.config.certificate = self.pki["leaf_pem"].encode("ascii")
        install = Mock()
        self.h.configManager.certificateManager.InstallServerCertificate = install
        r = vci.plan_one(self.item, self.facts, True, 5, bundle_cas=[self.pki["root"]], exit_maintenance=True)
        self.assertEqual(r["status"], "ready", r)
        self.assertTrue(r["resume"])
        elapsed = [0]
        bad = vci.install_esxi(
            r, self.facts, 1, False, exit_maintenance=True, tls=lambda *args: b"old certificate",
            clock=lambda: elapsed[0], sleep=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds)
        )
        self.assertEqual(bad["code"], "SA-VMCERT-17")
        self.assertEqual(self.h.exit_calls, [])
        tls = Mock(return_value=self.pki["leaf_der"])
        out = vci.install_esxi(r, self.facts, 1, False, exit_maintenance=True, tls=tls)
        self.assertEqual(out["status"], "installed", out)
        tls.assert_called_once()
        install.assert_not_called()
        self.assertEqual(len(self.h.exit_calls), 1)
        self.assertFalse(vci.shows_new({"not_after": self.item["cert"]["not_after"], "issuer": self.item["cert"]["issuer"]},
                                       self.item["cert"]))

    def test_05_unknown_health_never_allows_exit(self):
        for status in ("gray", "unknown", "yellow"):
            self.h.overallStatus = status
            result = vcert.exit_maintenance_one(self.h, timeout=0)
            self.assertEqual(result["code"], "SA-VMCERT-07")
            self.assertEqual(self.h.exit_calls, [])
        t = [0]
        self.h.overallStatus = "gray"

        def healthy_after_sleep(seconds):
            t[0] += seconds
            self.h.overallStatus = "green"

        self.assertEqual(vcert.exit_maintenance_one(self.h, 3, sleep=healthy_after_sleep, clock=lambda: t[0])["status"], "exited")

    def test_06_directory_root_cannot_anchor_its_own_chain(self):
        for trust_check in (True, False):
            r = vci.plan_one(self.item, self.facts, trust_check, 5)
            self.assertEqual((r["status"], r["code"]), ("held", "SA-VMCERT-15"))
        root = vverify.describe_cert(self.pki["root"])
        self.facts.roots = {root["sha256"]: root["pem"]}
        r = vci.plan_one(self.item, self.facts, True, 5)
        self.assertEqual(r["status"], "ready", r)
        self.assertEqual([x["sha256"] for x in r["chain"]], [self.item["chain"][0]["sha256"], root["sha256"]])

    def test_11_documented_survey_upgrade_matches_workflow_manifest(self):
        workflow_name = "vCenter and ESXi certificate install, with an approval"
        manifest = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())
        workflow = next(w for w in manifest["workflows"] if w["name"] == workflow_name)
        questions = {q["variable"]: q for q in workflow["survey"]}
        docs = (ROOT / "docs/VMWARE.md").read_text().split("### Upgrade the install workflow survey from 1.148.4", 1)[1]
        docs = docs.split("### Shared pending", 1)[0]
        self.assertIn("clear **Required**", docs)
        self.assertIn("Keep the existing site questions", docs)
        for key in questions:
            self.assertFalse(questions[key]["required"])
            self.assertIn(key, docs)

    def test_12_discovery_passes_an_empty_inventory_filter(self):
        tasks = yaml.safe_load((TASKS / "cert_install_check.yml").read_text())
        task = next(t for t in tasks if "read target certificates" in t["name"])
        self.assertEqual(task["vars"]["_vcert_only_in"], "{{ _vci_for }}")
        self.assertEqual(vf.vmware_cert_targets([TARGET], []), [TARGET])
        self.assertEqual(vf.vmware_cert_plan([TARGET], {"only": []})["certs"][0]["name"], HOST)

    def test_named_request_checks_complete_inventory_and_uses_name_setting(self):
        from jinja2.nativetypes import NativeEnvironment
        tasks = yaml.safe_load((TASKS / "cert_install_check.yml").read_text())
        read = next(t for t in tasks if "_vcert_request_targets" in t.get("vars", {}))
        self.assertIs(read["vars"]["_vcert_exact_in"], True)
        template = next(t["vars"]["_ci_pending_in"] for t in tasks if "_ci_pending_in" in t.get("vars", {}))
        env = NativeEnvironment()
        env.filters["bool"] = bool
        for verify in (True, False):
            item, = env.from_string(template).render(_vcert={"certs": [TARGET]}, _vci_ritm="RITM01",
                                                     vmware_cert_install_verify_name=verify)
            self.assertIs(item["match_host"], verify)

    def test_13_disconnected_host_reconnects_before_certificate_manager_access(self):
        host = self.h
        host.runtime.connectionState = "disconnected"

        class DisconnectedHost:
            name = HOST
            runtime = host.runtime
            config = NS(certificate=None)
            reconnects = 0

            @property
            def configManager(self):
                if self.runtime.connectionState != "connected":
                    raise RuntimeError("unavailable certificate manager")
                return host.configManager

            def ReconnectHost_Task(self):
                self.reconnects += 1
                self.runtime.connectionState = "connected"
                self.config.certificate = InstallGateTests.pki["leaf_pem"].encode("ascii")
                return _Task("success")

            def ExitMaintenanceMode_Task(self, **kw):
                return host.ExitMaintenanceMode_Task(**kw)

        h = DisconnectedHost()
        self.facts.hosts[HOST] = h
        self.assertEqual(vci.host_state(h)["connection"], "disconnected")
        r = vci.plan_one(self.item, self.facts, True, 5, bundle_cas=[self.pki["root"]])
        self.assertEqual(r["status"], "ready", r)
        out = vci.install_esxi(r, self.facts, 1, False, tls=lambda *args: self.pki["leaf_der"])
        self.assertEqual(out["status"], "installed", out)
        self.assertEqual(h.reconnects, 1)

    def test_14_future_leaf_and_ca_are_both_refused(self):
        for pki, code in ((_make_pki(leaf_future=True), "SA-VMCERT-14"),
                          (_make_pki(int_future=True), "SA-VMCERT-15")):
            item = dict(self.item, cert=vverify.describe_cert(pki["leaf"]),
                        chain=[vverify.describe_cert(pki[n]) for n in ("inter", "root")])
            r = vci.plan_one(item, self.facts, True, 5, bundle_cas=[pki["root"]])
            self.assertEqual((r["status"], r["code"]), ("held", code), r)

    def test_15_check_mode_requires_maintenance_privilege(self):
        self.auth.return_value = [False]
        self.h.runtime.inMaintenanceMode = False
        with patch.object(vcert, "connect", return_value=self.facts.si), patch.object(vcert, "_host", return_value=self.h), patch.object(vcert, "disconnect"):
            row, = vcert.run_maintenance(NS(check_mode=True), "maintenance_enter", [TARGET], "noAction", 1, True, 1)
        self.assertEqual(row["code"], "SA-VMCERT-22")
        self.auth.assert_called_once_with(entity=self.h, sessionId="test-session", privId=["Host.Config.Maintenance"])
        self.assertEqual(self.h.enter_calls, [])
        self.h.runtime.inMaintenanceMode = True
        plan = vci.plan_one(self.item, self.facts, True, 5, bundle_cas=[self.pki["root"]], exit_maintenance=True)
        self.assertEqual(plan["code"], "SA-VMCERT-22")


if __name__ == "__main__":
    unittest.main()
