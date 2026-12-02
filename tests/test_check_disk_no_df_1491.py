#!/usr/bin/env python3
"""1.149.1: when df cannot run on a host (sudo password, no /bin/bash, no Python), the disk check fails with
"df could not run on this host: <why>" - not "'dict object' has no attribute 'stdout_lines'".
Run: python3 tests/test_check_disk_no_df_1491.py"""
import os
import subprocess
import tempfile
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLAY = """- hosts: all
  gather_facts: false
  tasks:
    - block:
        - ansible.builtin.include_role: {name: "{{ role }}"}
      rescue:
        - ansible.builtin.debug: {msg: "RESULT {{ ansible_failed_result.msg }}"}
"""


class NoDf(unittest.TestCase):
    def run_role(self, role):
        with tempfile.TemporaryDirectory() as d:
            play = os.path.join(d, "play.yml")
            with open(play, "w") as fh:
                fh.write(PLAY)
            env = dict(os.environ, ANSIBLE_ROLES_PATH=os.path.join(REPO, "roles"), ANSIBLE_NOCOLOR="1",
                       ANSIBLE_LOCAL_TEMP=os.path.join(d, "tmp"), ANSIBLE_LOCALHOST_WARNING="False")
            # a Python that does not exist: the shell module cannot run, as on a host without Python
            r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                                "-e", "ansible_python_interpreter=/nonexistent/python3", "-e", "role=" + role, play],
                               capture_output=True, text=True, env=env, timeout=300)
            return r.stdout + r.stderr

    def test_disk_says_why(self):
        out = self.run_role("check_disk")
        self.assertIn("RESULT df could not run on this host", out, out[-2000:])
        self.assertNotIn("has no attribute", out)

    def test_services_says_why(self):
        out = self.run_role("check_services")
        self.assertIn("RESULT systemctl could not list the units", out, out[-2000:])      # already guarded (rc)
        self.assertNotIn("has no attribute", out)


if __name__ == "__main__":
    unittest.main()
