#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Tests for scripts/create_apps.py.

    python3 scripts/test_create_apps.py        (or: python3 -m unittest discover scripts)

Standard library only. Nothing here reaches Google Cloud or GitHub, opens a
browser or runs gcloud: every program and network call is replaced by a fake.
The private key used is a made-up text, not a key.
"""
import base64
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import create_apps as ca  # noqa: E402

GCLOUD = "/fake/gcloud"
FAKE_PEM = "-----BEGIN FAKE-----\nnot a key\n-----END FAKE-----\n"
BASE = ["--org", "acme", "--project", "acme-shared"]


def decoded(value):
    """The "data" of a stored value, with every entry base64-decoded."""
    return {key: base64.b64decode(text).decode("utf-8")
            for key, text in value["data"].items()}


def parse(argv):
    """parse_args(argv) -> (exit code, namespace or None, error text)."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            return 0, ca.parse_args(argv), ""
        except SystemExit as e:
            return (e.code if isinstance(e.code, int) else 1), None, err.getvalue()


def clean_env():
    """The environment without SHARED_PROJECT."""
    env = dict(os.environ)
    env.pop("SHARED_PROJECT", None)
    return mock.patch.dict(os.environ, env, clear=True)


class FakeRun:
    """Stands in for create_apps.run: records each call, runs nothing.

    `existing` holds the names of the secrets that are already stored.
    """

    def __init__(self, existing=(), account="someone", project_ok=True,
                 describe_error=None, values=None, access_error=None):
        self.values = dict(values or {})  # name -> what "access" prints
        self.access_error = access_error
        self.existing = set(existing) | set(self.values)
        self.account = account
        self.project_ok = project_ok
        self.describe_error = describe_error
        self.calls = []  # (cmd, stdin)

    def __call__(self, cmd, stdin=None, timeout=60):
        self.calls.append((list(cmd), stdin))
        words = cmd[1:]
        if words[:2] == ["auth", "list"]:
            return 0, self.account, ""
        if words[:2] == ["projects", "describe"]:
            return (0, "ok", "") if self.project_ok else (1, "", "not allowed")
        if words[:2] == ["secrets", "describe"]:
            if self.describe_error:
                return 1, "", self.describe_error
            if words[2] in self.existing:
                return 0, "name: " + words[2], ""
            return 1, "", "ERROR: (gcloud.secrets.describe) NOT_FOUND: Secret not found"
        if words[:2] == ["secrets", "create"]:
            self.existing.add(words[2])
            return 0, "", ""
        if words[:3] == ["secrets", "versions", "add"]:
            return 0, "", ""
        if words[:4] == ["secrets", "versions", "access", "latest"]:
            if self.access_error:
                return 1, "", self.access_error
            return 0, self.values[words[words.index("--secret") + 1]], ""
        raise AssertionError(f"unexpected command: {cmd}")

    def commands(self):
        return [cmd for cmd, _ in self.calls]


class Arguments(unittest.TestCase):
    def test_minimum(self):
        with clean_env():
            code, args, _ = parse(BASE)
        self.assertEqual(code, 0)
        self.assertEqual(args.org, "acme")
        self.assertEqual(args.project, "acme-shared")
        self.assertIsNone(args.cd_repo)
        self.assertFalse(args.replace)
        self.assertFalse(args.no_prompt)

    def test_org_is_required(self):
        with clean_env():
            code, _, err = parse(["--project", "acme-shared"])
        self.assertEqual(code, 2)
        self.assertIn("--org", err)

    def test_org_must_be_a_name_not_a_url(self):
        for bad in ("https://github.com/acme", "acme/repo", "acme_co", ""):
            with clean_env():
                code, _, err = parse(["--org", bad, "--project", "acme-shared"])
            self.assertEqual(code, 2, bad)
            self.assertIn("organization", err)

    def test_project_is_required(self):
        with clean_env():
            code, _, err = parse(["--org", "acme"])
        self.assertEqual(code, 2)
        self.assertIn("SHARED_PROJECT", err)

    def test_project_from_the_environment(self):
        with mock.patch.dict(os.environ, {"SHARED_PROJECT": "acme-shared"}):
            code, args, _ = parse(["--org", "acme"])
        self.assertEqual(code, 0)
        self.assertEqual(args.project, "acme-shared")

    def test_project_argument_wins_over_the_environment(self):
        with mock.patch.dict(os.environ, {"SHARED_PROJECT": "acme-other"}):
            code, args, _ = parse(BASE)
        self.assertEqual(code, 0)
        self.assertEqual(args.project, "acme-shared")

    def test_bad_project_is_refused(self):
        for bad in ("Acme-Shared", "acme", "1acme-shared", "acme_shared",
                    "acme-shared-", "acme shared", "a" * 31):
            with clean_env():
                code, _, err = parse(["--org", "acme", "--project", bad])
            self.assertEqual(code, 2, bad)
            self.assertIn("project id", err)

    def test_bad_project_in_the_environment_is_refused(self):
        with mock.patch.dict(os.environ, {"SHARED_PROJECT": "Not A Project"}):
            code, _, err = parse(["--org", "acme"])
        self.assertEqual(code, 2)
        self.assertIn("project id", err)

    def test_cd_repo_must_be_org_slash_name(self):
        with clean_env():
            code, _, err = parse(BASE + ["--cd-repo", "continuous-deployment"])
        self.assertEqual(code, 2)
        self.assertIn("org/name", err)

    def test_cd_repo_under_another_account_is_refused(self):
        # The personal account form of the k3s script: a repo under a
        # person's own account.
        with clean_env():
            code, _, err = parse(BASE + ["--cd-repo", "someone/continuous-deployment"])
        self.assertEqual(code, 2)
        self.assertIn("does not belong to the organization acme", err)
        self.assertIn("personal account", err)

    def test_cd_repo_owner_case_does_not_matter(self):
        with clean_env():
            code, args, _ = parse(BASE + ["--cd-repo", "Acme/continuous-deployment"])
        self.assertEqual(code, 0)
        self.assertEqual(args.cd_repo, "Acme/continuous-deployment")

    def test_app_names_are_limited(self):
        with clean_env():
            code, _, err = parse(BASE + ["--app-name", "x" * 35])
            self.assertEqual(code, 2)
            self.assertIn("--app-name must be 1 to 34 characters", err)
            code, _, err = parse(BASE + ["--cd-repo", "acme/cd",
                                         "--cd-app-name", "x" * 35])
            self.assertEqual(code, 2)
            self.assertIn("--cd-app-name must be 1 to 34 characters", err)
            code, _, _ = parse(BASE + ["--app-name", "x" * 34])
            self.assertEqual(code, 0)

    def test_cd_app_name_needs_cd_repo(self):
        with clean_env():
            code, _, err = parse(BASE + ["--cd-app-name", "my-cd"])
        self.assertEqual(code, 2)
        self.assertIn("--cd-repo", err)

    def test_timeout_must_be_positive(self):
        with clean_env():
            code, _, _ = parse(BASE + ["--timeout-minutes", "0"])
        self.assertEqual(code, 2)


class PersonalAccount(unittest.TestCase):
    def test_personal_account_is_refused(self):
        with mock.patch.object(ca, "github", return_value={
                "login": "someone", "type": "User"}):
            with self.assertRaises(ca.Fail) as caught:
                ca.check_org("someone")
        text = str(caught.exception)
        self.assertIn("personal GitHub account", text)
        self.assertIn("organization is required", text)

    def test_organization_is_accepted_with_githubs_spelling(self):
        with mock.patch.object(ca, "github", return_value={
                "login": "Acme", "type": "Organization"}) as fake:
            self.assertEqual(ca.check_org("acme"), "Acme")
        self.assertEqual(fake.call_args.args[:2], ("GET", "/users/acme"))
        self.assertIsNone(fake.call_args.kwargs.get("token"))

    def test_unknown_name_is_refused(self):
        with mock.patch.object(ca, "github",
                               side_effect=ca.GitHubError(404, "not found")):
            with self.assertRaises(ca.Fail) as caught:
                ca.check_org("acme")
        self.assertIn("no organization called acme", str(caught.exception))


class Names(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(ca.default_runner_app_name("acme"), "gom-runner-acme")
        self.assertEqual(ca.default_cd_app_name("acme"), "gom-cd-acme")

    def test_cut_to_34_characters(self):
        long_org = "a" * 39
        for make in (ca.default_runner_app_name, ca.default_cd_app_name):
            name = make(long_org)
            self.assertEqual(len(name), 34)
            self.assertEqual(ca.APP_NAME_MAX, 34)

    def test_cut_never_ends_in_a_hyphen(self):
        # "gom-runner-" is 11 characters; the 34th falls on the hyphen.
        org = "a" * 22 + "-bcd"
        name = ca.default_runner_app_name(org)
        self.assertEqual(name, "gom-runner-" + "a" * 22)
        self.assertLessEqual(len(name), 34)

    def test_plan_uses_defaults_and_overrides(self):
        with clean_env():
            _, args, _ = parse(BASE + ["--cd-repo", "acme/cd"])
        plans = ca.plan_apps(args, "acme")
        self.assertEqual([p["name"] for p in plans],
                         ["gom-runner-acme", "gom-cd-acme"])
        self.assertEqual([p["secret"] for p in plans],
                         ["gom-runner-github-app", "gkemanager-global-cd-repo-secret"])
        with clean_env():
            _, args, _ = parse(BASE + ["--cd-repo", "acme/cd", "--app-name",
                                       "my-runner", "--cd-app-name", "my-cd"])
        self.assertEqual([p["name"] for p in ca.plan_apps(args, "acme")],
                         ["my-runner", "my-cd"])

    def test_plan_without_cd_repo_is_the_runner_app_only(self):
        with clean_env():
            _, args, _ = parse(BASE)
        plans = ca.plan_apps(args, "acme")
        self.assertEqual([p["what"] for p in plans], ["runner App"])

    def test_plan_with_record_repos(self):
        with clean_env():
            _, args, _ = parse(BASE + ["--record-repo", "acme/boot",
                                       "--record-repo", "acme/core-stack"])
        plans = ca.plan_apps(args, "acme")
        self.assertEqual([p["what"] for p in plans], ["runner App", "record App"])
        self.assertEqual(plans[1]["name"], "gom-record-acme")
        self.assertEqual(plans[1]["secret"], "gom-record-github-app")
        self.assertEqual(plans[1]["repos"], ["acme/boot", "acme/core-stack"])
        self.assertEqual(plans[1]["template"]["default_permissions"],
                         {"contents": "write", "pull_requests": "write",
                          "metadata": "read"})

    def test_record_repo_refusals(self):
        for extra in (["--record-app-name", "x"],
                      ["--record-repo", "other/boot"],
                      ["--record-repo", "acme/boot", "--record-repo", "Acme/Boot"]):
            with clean_env():
                code, _, _ = parse(BASE + extra)
            self.assertEqual(code, 2, extra)

    def test_plan_refuses_a_record_app_named_as_another(self):
        with clean_env():
            _, args, _ = parse(BASE + ["--record-repo", "acme/boot", "--app-name",
                                       "same", "--record-app-name", "SAME"])
        with self.assertRaises(ca.Fail):
            ca.plan_apps(args, "acme")

    def test_plan_refuses_two_apps_with_one_name(self):
        with clean_env():
            _, args, _ = parse(BASE + ["--cd-repo", "acme/cd", "--app-name",
                                       "same", "--cd-app-name", "Same"])
        with self.assertRaises(ca.Fail):
            ca.plan_apps(args, "acme")


class Manifests(unittest.TestCase):
    def test_runner_app(self):
        manifest = ca.build_manifest(ca.runner_manifest_template(),
                                     "gom-runner-acme",
                                     "http://127.0.0.1:1234/callback")
        self.assertEqual(manifest["default_permissions"], {
            "organization_self_hosted_runners": "write",
            "metadata": "read",
        })
        self.assertIs(manifest["public"], False)
        self.assertNotIn("hook_attributes", manifest)
        self.assertEqual(manifest["default_events"], [])
        self.assertEqual(manifest["name"], "gom-runner-acme")
        self.assertEqual(manifest["redirect_url"], "http://127.0.0.1:1234/callback")
        self.assertTrue(manifest["url"].startswith("https://"))

    def test_cd_app(self):
        manifest = ca.build_manifest(ca.cd_manifest_template(), "gom-cd-acme",
                                     "http://127.0.0.1:1234/callback")
        self.assertEqual(manifest["default_permissions"], {
            "contents": "write",
            "pull_requests": "write",
            "metadata": "read",
        })
        self.assertIs(manifest["public"], False)
        self.assertNotIn("hook_attributes", manifest)
        self.assertEqual(manifest["default_events"], [])

    def test_templates_are_not_shared(self):
        first = ca.runner_manifest_template()
        first["default_permissions"]["contents"] = "write"
        self.assertNotIn("contents", ca.runner_manifest_template()["default_permissions"])

    def test_start_page_posts_the_manifest_to_the_organization(self):
        manifest = ca.build_manifest(ca.runner_manifest_template(), "n", "http://x/callback")
        url = ca.new_app_url("acme", "the-state")
        self.assertEqual(
            url, "https://github.com/organizations/acme/settings/apps/new?state=the-state")
        page = ca.build_start_page(manifest, url)
        self.assertIn('action="https://github.com/organizations/acme/settings/apps/new', page)
        self.assertIn("organization_self_hosted_runners", page)

    def test_settings_url(self):
        self.assertEqual(
            ca.app_settings_url("acme", "gom-runner-acme"),
            "https://github.com/organizations/acme/settings/apps/gom-runner-acme")


class StoredFormats(unittest.TestCase):
    def test_runner_secret(self):
        value = ca.build_runner_secret(123456, 7890, FAKE_PEM, "acme")
        self.assertEqual(list(value), ["data"])
        self.assertEqual(decoded(value), {
            "github_app_id": "123456",
            "github_app_installation_id": "7890",
            "github_app_private_key": FAKE_PEM,
            "github_org_url": "https://github.com/acme",
        })

    def test_runner_secret_reads_as_the_register_script_reads_it(self):
        # The same steps as the register script's Python.
        text = json.dumps(ca.build_runner_secret(123456, 7890, FAKE_PEM, "acme"))
        d = json.loads(text).get("data", {})
        get = lambda k: base64.b64decode(d[k]).decode().strip()  # noqa: E731
        self.assertEqual(get("github_org_url").rstrip("/").rsplit("/", 1)[-1], "acme")
        self.assertEqual(get("github_app_id"), "123456")
        self.assertEqual(get("github_app_installation_id"), "7890")
        self.assertEqual(get("github_app_private_key") + "\n", FAKE_PEM)

    def test_cd_secret(self):
        value = ca.build_cd_secret(123456, 7890, FAKE_PEM)
        self.assertEqual(list(value), ["data"])
        self.assertEqual(decoded(value), {
            "githubAppID": "123456",
            "githubAppInstallationID": "7890",
            "githubAppPrivateKey": FAKE_PEM,
        })


class GcloudCommands(unittest.TestCase):
    def test_command_lines(self):
        self.assertEqual(ca.cmd_auth_list(GCLOUD), [
            GCLOUD, "auth", "list", "--filter=status:ACTIVE",
            "--format=value(account)"])
        self.assertEqual(ca.cmd_project_describe(GCLOUD, "acme-shared"), [
            GCLOUD, "projects", "describe", "acme-shared"])
        self.assertEqual(ca.cmd_secret_describe(GCLOUD, "acme-shared", "s"), [
            GCLOUD, "secrets", "describe", "s", "--project", "acme-shared"])
        self.assertEqual(ca.cmd_secret_create(GCLOUD, "acme-shared", "s"), [
            GCLOUD, "secrets", "create", "s", "--project", "acme-shared",
            "--replication-policy", "automatic",
            "--labels", "managed-by=gkemanager-bootstrap"])
        self.assertEqual(ca.cmd_secret_add_version(GCLOUD, "acme-shared", "s"), [
            GCLOUD, "secrets", "versions", "add", "s", "--project",
            "acme-shared", "--data-file=-"])
        self.assertEqual(ca.cmd_secret_access(GCLOUD, "acme-shared", "s"), [
            GCLOUD, "secrets", "versions", "access", "latest", "--secret", "s",
            "--project", "acme-shared"])

    def test_preflight_runs_the_two_checks(self):
        fake = FakeRun()
        with mock.patch.object(ca, "run", fake):
            ca.preflight(GCLOUD, "acme-shared")
        self.assertEqual(fake.commands(), [
            ca.cmd_auth_list(GCLOUD),
            ca.cmd_project_describe(GCLOUD, "acme-shared")])

    def test_preflight_not_signed_in(self):
        fake = FakeRun(account="")
        with mock.patch.object(ca, "run", fake):
            with self.assertRaises(ca.Fail) as caught:
                ca.preflight(GCLOUD, "acme-shared")
        self.assertIn("not signed in", str(caught.exception))
        self.assertEqual(len(fake.calls), 1)

    def test_preflight_does_not_show_the_account(self):
        fake = FakeRun(account="person@example.com")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ca, "run", fake), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ca.preflight(GCLOUD, "acme-shared")
        self.assertNotIn("person@example.com", out.getvalue() + err.getvalue())

    def test_preflight_project_not_readable(self):
        fake = FakeRun(project_ok=False)
        with mock.patch.object(ca, "run", fake):
            with self.assertRaises(ca.Fail) as caught:
                ca.preflight(GCLOUD, "acme-shared")
        self.assertIn("cannot read the project acme-shared", str(caught.exception))

    def test_store_creates_a_missing_secret_then_adds_a_version(self):
        fake = FakeRun()
        value = ca.build_cd_secret(1, 2, FAKE_PEM)
        with mock.patch.object(ca, "run", fake):
            ca.store_secret(GCLOUD, "acme-shared", ca.CD_SECRET, value)
        self.assertEqual(fake.commands(), [
            ca.cmd_secret_describe(GCLOUD, "acme-shared", ca.CD_SECRET),
            ca.cmd_secret_create(GCLOUD, "acme-shared", ca.CD_SECRET),
            ca.cmd_secret_add_version(GCLOUD, "acme-shared", ca.CD_SECRET)])
        # The value goes in on standard input, and only there.
        self.assertEqual([stdin for _, stdin in fake.calls[:2]], [None, None])
        self.assertEqual(json.loads(fake.calls[2][1].decode("utf-8")), value)

    def test_store_does_not_create_an_existing_secret(self):
        fake = FakeRun(existing=[ca.RUNNER_SECRET])
        with mock.patch.object(ca, "run", fake):
            ca.store_secret(GCLOUD, "acme-shared", ca.RUNNER_SECRET,
                            ca.build_runner_secret(1, 2, FAKE_PEM, "acme"))
        self.assertEqual(fake.commands(), [
            ca.cmd_secret_describe(GCLOUD, "acme-shared", ca.RUNNER_SECRET),
            ca.cmd_secret_add_version(GCLOUD, "acme-shared", ca.RUNNER_SECRET)])

    def test_the_key_is_never_on_a_command_line(self):
        fake = FakeRun()
        value = ca.build_runner_secret(1, 2, FAKE_PEM, "acme")
        with mock.patch.object(ca, "run", fake):
            ca.store_secret(GCLOUD, "acme-shared", ca.RUNNER_SECRET, value)
        key = value["data"]["github_app_private_key"]
        for cmd in fake.commands():
            for word in cmd:
                self.assertNotIn(key, word)
                self.assertNotIn("FAKE", word)

    def test_describe_error_that_is_not_not_found_stops(self):
        fake = FakeRun(describe_error="PERMISSION_DENIED: no access")
        with mock.patch.object(ca, "run", fake):
            with self.assertRaises(ca.Fail):
                ca.secret_exists(GCLOUD, "acme-shared", ca.CD_SECRET)


class ExistingSecret(unittest.TestCase):
    def test_refused_without_replace(self):
        fake = FakeRun(existing=[ca.RUNNER_SECRET])
        with mock.patch.object(ca, "run", fake):
            with self.assertRaises(ca.Fail) as caught:
                ca.check_nothing_exists(GCLOUD, "acme-shared",
                                        [ca.RUNNER_SECRET, ca.CD_SECRET], False)
        text = str(caught.exception)
        self.assertIn(ca.RUNNER_SECRET, text)
        self.assertNotIn(ca.CD_SECRET, text)
        self.assertIn("--replace", text)
        # It only looked.
        self.assertTrue(all(cmd[1:3] == ["secrets", "describe"]
                            for cmd in fake.commands()))

    def test_allowed_with_replace(self):
        fake = FakeRun(existing=[ca.RUNNER_SECRET])
        out = io.StringIO()
        with mock.patch.object(ca, "run", fake), contextlib.redirect_stdout(out):
            ca.check_nothing_exists(GCLOUD, "acme-shared",
                                    [ca.RUNNER_SECRET], True)
        self.assertIn(ca.RUNNER_SECRET, out.getvalue())

    def test_nothing_stored_is_fine(self):
        fake = FakeRun()
        with mock.patch.object(ca, "run", fake):
            ca.check_nothing_exists(GCLOUD, "acme-shared",
                                    [ca.RUNNER_SECRET, ca.CD_SECRET], False)
        self.assertEqual(len(fake.calls), 2)


class WholeRun(unittest.TestCase):
    """main() with every program, GitHub call and browser step faked."""

    def run_main(self, argv, fake, create_app=None, wait=None):
        def no_app(*args, **kwargs):
            raise AssertionError("an App must not be created here")

        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(clean_env())
            stack.enter_context(mock.patch.object(ca, "run", fake))
            stack.enter_context(mock.patch.object(
                ca, "find_tools",
                return_value={"gcloud": GCLOUD, "openssl": "/fake/openssl"}))
            stack.enter_context(mock.patch.object(
                ca, "check_org", side_effect=lambda org: org))
            stack.enter_context(mock.patch.object(
                ca, "create_app", side_effect=create_app or no_app))
            stack.enter_context(mock.patch.object(
                ca, "wait_for_installation", side_effect=wait or no_app))
            stack.enter_context(mock.patch.object(ca.webbrowser, "open",
                                                  return_value=True))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = ca.main(argv)
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def fake_create_app(template, app_name, org, timeout_minutes):
        return {"id": 100 + len(app_name), "slug": app_name, "name": app_name,
                "client_id": "Iv1.fake", "pem": FAKE_PEM,
                "html_url": f"https://github.com/apps/{app_name}"}

    @staticmethod
    def fake_wait(openssl, client_id, pem, judge, with_repos, wanted,
                  timeout_minutes):
        return (555, "acme/cd") if with_repos else (444, "acme")

    def test_existing_secret_refused_before_any_app_is_created(self):
        for existing in ([ca.RUNNER_SECRET], [ca.CD_SECRET],
                         [ca.RUNNER_SECRET, ca.CD_SECRET]):
            fake = FakeRun(existing=existing)
            code, out, err = self.run_main(
                BASE + ["--cd-repo", "acme/cd", "--no-prompt"], fake)
            self.assertEqual(code, 1, existing)
            self.assertIn("this already exists", err)
            self.assertIn("no App was created", err)
            for name in existing:
                self.assertIn(name, err)
            # Nothing was written: no create, no new version.
            for cmd in fake.commands():
                self.assertNotIn("create", cmd)
                self.assertNotIn("versions", cmd)
            self.assertNotIn("Opening your browser", out)

    def test_runner_app_only(self):
        fake = FakeRun()
        code, out, err = self.run_main(BASE + ["--no-prompt"], fake,
                                       self.fake_create_app, self.fake_wait)
        self.assertEqual((code, err), (0, ""))
        added = [(cmd, stdin) for cmd, stdin in fake.calls
                 if cmd[1:4] == ["secrets", "versions", "add"]]
        # The runner App, then the same App again where core-stack's runner
        # sets read it.
        self.assertEqual([cmd for cmd, _ in added], [
            ca.cmd_secret_add_version(GCLOUD, "acme-shared", "gom-runner-github-app"),
            ca.cmd_secret_add_version(GCLOUD, "acme-shared",
                                      "gkemanager-global-arc-global-arc-runner-acme")])
        for _, stdin in added:
            self.assertEqual(decoded(json.loads(stdin.decode("utf-8"))), {
                "github_app_id": str(100 + len("gom-runner-acme")),
                "github_app_installation_id": "444",
                "github_app_private_key": FAKE_PEM,
                "github_org_url": "https://github.com/acme",
            })
        self.assertIn("gkemanager-global-arc-global-arc-runner-acme", out)
        self.assertIn("gom-runner-github-app", out)
        self.assertNotIn("gkemanager-global-cd-repo-secret", out)
        # What comes next: the two files, then shared services. Not setup.sh again.
        self.assertIn("commit and push them", out)
        self.assertIn("scripts/shared-services.sh apply", out)
        self.assertNotIn("SHARED_SERVICES=1", out)

    def test_both_apps(self):
        fake = FakeRun()
        code, out, err = self.run_main(
            BASE + ["--cd-repo", "acme/cd", "--no-prompt"], fake,
            self.fake_create_app, self.fake_wait)
        self.assertEqual((code, err), (0, ""))
        added = {cmd[4]: json.loads(stdin.decode("utf-8"))
                 for cmd, stdin in fake.calls
                 if cmd[1:4] == ["secrets", "versions", "add"]}
        self.assertEqual(sorted(added),
                         ["gkemanager-global-arc-global-arc-runner-acme",
                          "gkemanager-global-cd-repo-secret", "gom-runner-github-app"])
        self.assertEqual(decoded(added["gkemanager-global-cd-repo-secret"]), {
            "githubAppID": str(100 + len("gom-cd-acme")),
            "githubAppInstallationID": "555",
            "githubAppPrivateKey": FAKE_PEM,
        })
        self.assertIn("App 1 of 2", out)
        self.assertIn("App 2 of 2", out)

    def test_three_apps(self):
        record_repos = ["acme/gkemanager-bootstrap", "acme/core-stack"]

        def wait(openssl, client_id, pem, judge, with_repos, wanted,
                 timeout_minutes):
            if not with_repos:
                return 444, "acme"
            if "nothing else" in wanted:
                return 666, list(record_repos)
            return 555, "acme/cd"

        fake = FakeRun()
        code, out, err = self.run_main(
            BASE + ["--cd-repo", "acme/cd", "--record-repo", record_repos[0],
                    "--record-repo", record_repos[1], "--no-prompt"], fake,
            self.fake_create_app, wait)
        self.assertEqual((code, err), (0, ""))
        added = {cmd[4]: json.loads(stdin.decode("utf-8"))
                 for cmd, stdin in fake.calls
                 if cmd[1:4] == ["secrets", "versions", "add"]}
        self.assertEqual(sorted(added), ["gkemanager-global-arc-global-arc-runner-acme",
                                         "gkemanager-global-cd-repo-secret",
                                         "gom-record-github-app",
                                         "gom-runner-github-app"])
        self.assertEqual(decoded(added["gom-record-github-app"]), {
            "githubAppID": str(100 + len("gom-record-acme")),
            "githubAppInstallationID": "666",
            "githubAppPrivateKey": FAKE_PEM,
        })
        self.assertIn("App 3 of 3", out)
        # Nothing to set on GitHub for the record App; never the key itself.
        self.assertNotIn("GOM_APP_", out)
        self.assertIn("no variable or secret to set on GitHub", out)
        self.assertNotIn("FAKE", out + err)

    def test_the_key_is_never_printed(self):
        fake = FakeRun()
        code, out, err = self.run_main(
            BASE + ["--cd-repo", "acme/cd", "--no-prompt"], fake,
            self.fake_create_app, self.fake_wait)
        self.assertEqual(code, 0)
        self.assertNotIn("FAKE", out + err)
        self.assertNotIn(ca.b64text(FAKE_PEM), out + err)

    def test_replace_adds_a_version_and_does_not_create(self):
        fake = FakeRun(existing=[ca.RUNNER_SECRET, ca.arc_secret_name("acme")])
        code, out, _ = self.run_main(BASE + ["--no-prompt", "--replace"], fake,
                                     self.fake_create_app, self.fake_wait)
        self.assertEqual(code, 0)
        self.assertFalse([cmd for cmd in fake.commands()
                          if cmd[1:3] == ["secrets", "create"]])
        self.assertTrue([cmd for cmd in fake.commands()
                         if cmd[1:4] == ["secrets", "versions", "add"]])

    def test_existing_copy_refused_before_any_app_is_created(self):
        fake = FakeRun(existing=[ca.arc_secret_name("acme")])
        code, out, err = self.run_main(BASE + ["--no-prompt"], fake)
        self.assertEqual(code, 1)
        self.assertIn("gkemanager-global-arc-global-arc-runner-acme", err)
        self.assertIn("no App was created", err)
        for cmd in fake.commands():
            self.assertNotIn("versions", cmd)

    def test_stopping_half_way_says_what_is_left_over(self):
        def wait_fails(*args, **kwargs):
            raise ca.Fail("gave up")

        fake = FakeRun()
        code, _, err = self.run_main(BASE + ["--no-prompt"], fake,
                                     self.fake_create_app, wait_fails)
        self.assertEqual(code, 1)
        self.assertIn("was already created on GitHub but is not stored", err)
        self.assertIn("https://github.com/organizations/acme/settings/apps/"
                      "gom-runner-acme/advanced", err)
        self.assertFalse([cmd for cmd in fake.commands()
                          if cmd[1:3] == ["secrets", "create"]])

    def test_second_app_failing_names_both(self):
        def create(template, app_name, org, timeout_minutes):
            if app_name == "gom-cd-acme":
                raise ca.Fail("gave up")
            return self.fake_create_app(template, app_name, org, timeout_minutes)

        fake = FakeRun()
        code, _, err = self.run_main(
            BASE + ["--cd-repo", "acme/cd", "--no-prompt"], fake,
            create, self.fake_wait)
        self.assertEqual(code, 1)
        self.assertIn("runner App gom-runner-acme was created and is stored", err)
        self.assertIn("--replace", err)


class ArcSecretOnly(WholeRun):
    """--arc-secret-only: the stored runner App, stored a second time."""

    STORED = json.dumps(ca.build_runner_secret(7, 444, FAKE_PEM, "Acme"))
    ONLY = BASE + ["--arc-secret-only"]

    def test_name_is_lower_case(self):
        self.assertEqual(ca.arc_secret_name("Acme-Corp"),
                         "gkemanager-global-arc-global-arc-runner-acme-corp")

    def test_copies_the_stored_app_and_makes_none(self):
        fake = FakeRun(values={ca.RUNNER_SECRET: self.STORED})
        code, out, err = self.run_main(self.ONLY, fake)  # no_app: none made
        self.assertEqual((code, err), (0, ""))
        added = [(cmd, stdin) for cmd, stdin in fake.calls
                 if cmd[1:4] == ["secrets", "versions", "add"]]
        self.assertEqual([cmd for cmd, _ in added], [ca.cmd_secret_add_version(
            GCLOUD, "acme-shared", "gkemanager-global-arc-global-arc-runner-acme")])
        self.assertEqual(json.loads(added[0][1].decode("utf-8")),
                         json.loads(self.STORED))
        self.assertIn("gkemanager-global-arc-global-arc-runner-acme", out)

    def test_the_key_is_never_printed_or_on_a_command_line(self):
        fake = FakeRun(values={ca.RUNNER_SECRET: self.STORED})
        code, out, err = self.run_main(self.ONLY, fake)
        self.assertEqual(code, 0)
        self.assertNotIn("FAKE", out + err)
        self.assertNotIn(ca.b64text(FAKE_PEM), out + err)
        for cmd in fake.commands():
            self.assertNotIn(ca.b64text(FAKE_PEM), " ".join(cmd))

    def test_no_runner_app_stored(self):
        fake = FakeRun()
        code, out, err = self.run_main(self.ONLY, fake)
        self.assertEqual(code, 1)
        self.assertIn("there is no runner App to copy", err)

    def test_existing_copy_needs_replace(self):
        values = {ca.RUNNER_SECRET: self.STORED}
        fake = FakeRun(values=values, existing=[ca.arc_secret_name("acme")])
        code, out, err = self.run_main(self.ONLY, fake)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertFalse([c for c in fake.commands() if "versions" in c])
        fake = FakeRun(values=values, existing=[ca.arc_secret_name("acme")])
        code, out, err = self.run_main(self.ONLY + ["--replace"], fake)
        self.assertEqual((code, err), (0, ""))
        self.assertFalse([c for c in fake.commands()
                          if c[1:3] == ["secrets", "create"]])

    def test_another_organization_is_refused(self):
        fake = FakeRun(values={ca.RUNNER_SECRET: self.STORED})
        code, out, err = self.run_main(
            ["--org", "other", "--project", "acme-shared", "--arc-secret-only"], fake)
        self.assertEqual(code, 1)
        self.assertIn("https://github.com/Acme", err)
        self.assertFalse([c for c in fake.commands() if "add" in c])

    def test_a_value_in_another_form_is_not_copied(self):
        for stored in ("not json", json.dumps({"data": {"github_app_id": "x"}})):
            fake = FakeRun(values={ca.RUNNER_SECRET: stored})
            code, out, err = self.run_main(self.ONLY, fake)
            self.assertEqual(code, 1, stored)
            self.assertIn("not in the form", err)
            self.assertNotIn(stored, out + err)

    def test_a_failed_read_shows_only_the_error(self):
        fake = FakeRun(values={ca.RUNNER_SECRET: self.STORED},
                       access_error="PERMISSION_DENIED")
        code, out, err = self.run_main(self.ONLY, fake)
        self.assertEqual(code, 1)
        self.assertIn("PERMISSION_DENIED", err)

    def test_not_with_the_app_flags(self):
        for extra in (["--cd-repo", "acme/cd"], ["--record-repo", "acme/boot"],
                      ["--app-name", "x"]):
            with clean_env():
                code, _, err = parse(self.ONLY + extra)
            self.assertEqual(code, 2, extra)
            self.assertIn("--arc-secret-only makes no App", err)


class Installations(unittest.TestCase):
    @staticmethod
    def entry(account, selection="selected", repos=(), inst_id=1):
        return {"id": inst_id, "account": account, "selection": selection,
                "repos": list(repos), "url": "https://github.com/x"}

    def test_runner_app_waits_for_the_organization(self):
        inst_id, name, note = ca.judge_org_installation([], "acme")
        self.assertIsNone(inst_id)
        self.assertIn("waiting", note)

    def test_runner_app_accepts_any_repository_choice(self):
        for selection in ("all", "selected"):
            found = [self.entry("Acme", selection, inst_id=9)]
            self.assertEqual(ca.judge_org_installation(found, "acme"),
                             (9, "Acme", ""))

    def test_cd_app_on_the_cd_repo_only(self):
        found = [self.entry("acme", repos=["Acme/CD"], inst_id=7)]
        self.assertEqual(ca.judge_installations(found, "acme/cd"),
                         (7, "Acme/CD", ""))

    def test_cd_app_on_all_repositories_is_not_accepted(self):
        inst_id, _, note = ca.judge_installations(
            [self.entry("acme", "all")], "acme/cd")
        self.assertIsNone(inst_id)
        self.assertIn("All repositories", note)

    def test_cd_app_on_another_repo_is_not_accepted(self):
        inst_id, _, note = ca.judge_installations(
            [self.entry("acme", repos=["acme/cd", "acme/other"])], "acme/cd")
        self.assertIsNone(inst_id)
        self.assertIn("acme/other", note)


    def test_record_app_on_its_repos_only(self):
        wanted = ["acme/boot", "acme/core-stack"]
        found = [self.entry("acme", repos=["Acme/Boot", "acme/core-stack"], inst_id=8)]
        self.assertEqual(ca.judge_installations(found, wanted),
                         (8, ["Acme/Boot", "acme/core-stack"], ""))
        inst_id, _, note = ca.judge_installations(
            [self.entry("acme", repos=["acme/boot"])], wanted)
        self.assertIsNone(inst_id)
        self.assertIn("not on acme/core-stack", note)
        inst_id, _, note = ca.judge_installations(
            [self.entry("acme", repos=wanted + ["acme/other"])], wanted)
        self.assertIsNone(inst_id)
        self.assertIn("acme/other", note)
        self.assertIn("acme/boot, acme/core-stack and nothing else", note)
        inst_id, _, note = ca.judge_installations([self.entry("acme", "all")], wanted)
        self.assertIsNone(inst_id)


class Jwt(unittest.TestCase):
    def test_shape(self):
        seen = []

        def sign(data):
            seen.append(data)
            return b"sig"

        token = ca.build_jwt("Iv1.fake", sign, now=1000)
        head, body, tail = token.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(head))),
                         {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(body))),
                         {"iat": 940, "exp": 1540, "iss": "Iv1.fake"})
        self.assertEqual(seen, [(head + "." + body).encode("ascii")])
        self.assertEqual(base64.urlsafe_b64decode(pad(tail)), b"sig")


if __name__ == "__main__":
    unittest.main()
