# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/setup_destroy.py and the files of setup.sh --destroy.

    python3 -m unittest discover -s scripts -p 'test_setup_destroy.py'

Standard library only; nothing here reaches Google Cloud.
"""
import contextlib
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import setup_destroy as D  # noqa: E402


class States(unittest.TestCase):
    def test_count(self):
        self.assertEqual(D.state_resources(json.dumps({"resources": [{}, {}]})), 2)
        self.assertEqual(D.state_resources(json.dumps({"resources": []})), 0)
        self.assertEqual(D.state_resources("{}"), 0)

    def test_a_state_that_cannot_be_read_is_never_empty(self):
        for text in ("", "not json", "[]", None):
            self.assertEqual(D.state_resources(text), -1, repr(text))

    def test_what_each_state_is(self):
        what, blocks = D.what_a_state_is("shared-services/default.tfstate")
        self.assertIn("scripts/shared-services.sh destroy", what)
        self.assertTrue(blocks)
        what, blocks = D.what_a_state_is("environments/dev/dns/default.tfstate")
        self.assertIn("environment-dns", what)
        self.assertIn("dev", what)
        self.assertTrue(blocks)
        what, blocks = D.what_a_state_is("projects/acme-dev/clusters/c1/1-cluster/default.tfstate")
        self.assertIn("cluster c1", what)
        self.assertIn("bootstrap-destroy-cluster", what)
        self.assertTrue(blocks)
        what, blocks = D.what_a_state_is("something/else/default.tfstate")
        self.assertTrue(blocks, "a state this does not know still stops the teardown")

    def test_a_certificate_does_not_stop_it(self):
        what, blocks = D.what_a_state_is("environments/dev/lets-encrypt/default.tfstate")
        self.assertFalse(blocks)
        self.assertIn("certificate", what)

    def test_the_names_the_workflows_really_use(self):
        """The keys this recognises are the ones the stages write."""
        stage = (HERE / "run_terraform_stage.sh").read_text(encoding="utf-8")
        self.assertIn('key="${STATE_KEY:-projects/$project/clusters/$cluster/$stage}"', stage)
        self.assertIn("export STATE_KEY=shared-services", (HERE / "shared-services-run.sh").read_text(encoding="utf-8"))
        dns = (REPO / ".github/workflows/environment-dns.yml").read_text(encoding="utf-8")
        self.assertIn('STATE_KEY="environments/$ENVIRONMENT/dns"', dns)
        self.assertIn('key="environments/$env/lets-encrypt"', (HERE / "lets-encrypt-job.sh").read_text(encoding="utf-8"))


class InUse(unittest.TestCase):
    LINES = ["shared-services/default.tfstate\t0\n",
             "environments/dev/dns/default.tfstate\t3\n",
             "environments/dev/lets-encrypt/default.tfstate\t5\n",
             "projects/p/clusters/c1/1-cluster/default.tfstate\t-1\n",
             "\n"]

    def test_empty_states_are_not_listed(self):
        names = [name for name, _, _, _ in D.in_use(self.LINES)]
        self.assertNotIn("shared-services/default.tfstate", names)
        self.assertEqual(len(names), 3)

    def test_a_count_that_is_not_a_number_is_in_use(self):
        self.assertEqual(D.in_use(["shared-services/default.tfstate\t\n"])[0][1], -1)

    def run_cli(self, argv, stdin):
        out, saved = io.StringIO(), sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out):
                code = D.main(argv)
        finally:
            sys.stdin = saved
        return code, out.getvalue()

    def test_the_exit_code_the_script_reads(self):
        code, text = self.run_cli(["in-use"], "".join(self.LINES))
        self.assertEqual(code, D.BLOCKED)
        self.assertIn("environments/dev/dns/default.tfstate  (3 resource(s))", text)
        self.assertIn("(unreadable)", text)
        self.assertIn("does not stop this", text)
        code, text = self.run_cli(["in-use"], "shared-services/default.tfstate\t0\n")
        self.assertEqual((code, text), (0, ""))
        code, text = self.run_cli(["in-use"], "environments/dev/lets-encrypt/default.tfstate\t5\n")
        self.assertEqual(code, 0, "only a certificate: the teardown goes on")
        self.assertIn("certificate", text)
        self.assertEqual(self.run_cli(["count"], '{"resources": [1]}'), (0, "1\n"))
        self.assertEqual(self.run_cli(["count"], ""), (0, "-1\n"))

    def test_the_script_reads_that_exit_code(self):
        text = (HERE / "setup-destroy.sh").read_text(encoding="utf-8")
        self.assertIn(f'if [ "$rc" = {D.BLOCKED} ]; then', text)


class Settings(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.saved = D.settings.gcloud
        self.there = True

        class R:
            def __init__(self, code, out=""):
                self.returncode, self.stdout, self.stderr = code, out, ""

        def gcloud(*args, check=True):
            self.calls.append(args)
            if args[2] == "describe":
                return R(0 if self.there else 1)
            if args[2:4] == ("versions", "list"):
                return R(0, "projects/p/locations/global/parameters/x/versions/v1\n"
                            "projects/p/locations/global/parameters/x/versions/v2\n")
            return R(0)
        D.settings.gcloud = gcloud

    def tearDown(self):
        D.settings.gcloud = self.saved

    def test_versions_first_then_the_parameter(self):
        self.assertTrue(D.delete_settings("acme-shared"))
        deletes = [c for c in self.calls if "delete" in c]
        self.assertEqual([c[4] for c in deletes[:2]], ["v1", "v2"])
        self.assertEqual(deletes[2][:4], ("parametermanager", "parameters", "delete", D.settings.PARAMETER))
        for c in self.calls:
            self.assertIn("--project=acme-shared", c)

    def test_nothing_there_is_not_an_error(self):
        self.there = False
        self.assertFalse(D.delete_settings("acme-shared"))
        self.assertEqual(len(self.calls), 1)


class Files(unittest.TestCase):
    def text(self, path):
        return (REPO / path).read_bytes().decode("utf-8")

    def test_setup_sh_hands_over_before_it_makes_anything(self):
        text = self.text("setup.sh")
        hook = text.index('if [ "$arg" = --destroy ]; then')
        self.assertLess(hook, text.index(': "${SHARED_PROJECT:?set SHARED_PROJECT}"'))
        self.assertLess(hook, text.index("gcloud services enable"))
        self.assertIn("scripts/setup-destroy.sh", text)

    def test_unix_line_ends(self):
        for path in ("scripts/setup-destroy.sh", "scripts/setup_destroy.py"):
            self.assertNotIn("\r", self.text(path), path)

    def test_every_account_and_role_setup_makes_is_one_the_teardown_removes(self):
        setup, destroy = self.text("setup.sh"), self.text("scripts/setup-destroy.sh")
        accounts = set(re.findall(r"^\s+account (gom-[a-z-]+) ", setup, re.M))
        self.assertEqual(accounts, {"gom-runner", "gom-shared-services", "gom-lets-encrypt"})
        for name in accounts:
            self.assertIn(name, destroy)
        roles = set(re.findall(r'ensure_role "\$\w+" "?\$?(\w+)"? ', setup))
        roles.discard("env_certs_role")
        roles |= set(re.findall(r"env_certs_role=(\w+)", setup))
        self.assertEqual(roles, {"gomCnrmNodePools", "gomCnrmAppAccounts", "gomGkeFirewall", "gomEnvironmentCertsDns"})
        for name in roles:
            self.assertIn(name, destroy)

    def test_only_the_repository_setup_made_is_removed(self):
        setup, destroy = self.text("setup.sh"), self.text("scripts/setup-destroy.sh")
        described = re.search(r'REPOSITORY_DESCRIPTION="([^"]+)"', destroy).group(1)
        self.assertIn(f'--description "{described}"', setup)

    def test_the_bucket_goes_last_and_nothing_goes_before_the_confirmation(self):
        destroy = self.text("scripts/setup-destroy.sh")
        confirmed = destroy.index('[ "$confirm" = "$SHARED_PROJECT" ] ||')
        first_change = min(destroy.index(word) for word in (
            "remove-iam-policy-binding", "service-accounts delete", "roles delete", "repositories delete",
            "secrets delete", "delete-settings --project", "storage rm"))
        self.assertLess(confirmed, first_change)
        self.assertGreater(destroy.index("gcloud storage rm"), destroy.index("delete-settings --project"))

    def test_the_secrets_are_kept_unless_asked(self):
        destroy = self.text("scripts/setup-destroy.sh")
        self.assertIn('if [ "$delete_secrets" = 1 ] && [ -s "$work/secrets" ]; then', destroy)
        self.assertEqual(destroy.count("gcloud secrets delete"), 1)


if __name__ == "__main__":
    unittest.main()
