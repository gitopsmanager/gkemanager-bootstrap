# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings  # noqa: E402


class Merge(unittest.TestCase):
    def test_stored_values_and_the_names_steps_use(self):
        out = settings.merge({"CREATE_CLUSTER_STATE_BUCKET": "b", "SECRETS_PROJECT": "acme-shared"}, {})
        self.assertEqual(out["STATE_BUCKET"], "b")
        self.assertEqual(out["DNS_PROJECT"], "acme-shared")
        self.assertEqual(out["CORE_STACK_REPO"], "gitopsmanager/core-stack")

    def test_a_repository_variable_wins(self):
        out = settings.merge({"CD_REPO": "acme/cd", "DNS_PROJECT": "acme-dns"},
                             {"CD_REPO": "acme/other", "DNS_PROJECT": ""})
        self.assertEqual(out["CD_REPO"], "acme/other")
        self.assertEqual(out["DNS_PROJECT"], "acme-dns")

    def test_unknown_names_are_dropped(self):
        out = settings.merge({"SOMETHING": "x"}, {"GITHUB_TOKEN": "y", "PATH": "/tmp"})
        self.assertEqual(out, {"CORE_STACK_REPO": "gitopsmanager/core-stack"})

    def test_nothing_stored(self):
        out = settings.merge(None, {"CREATE_CLUSTER_STATE_BUCKET": "b"})
        self.assertEqual(out["STATE_BUCKET"], "b")


class Changed(unittest.TestCase):
    def test_an_empty_value_keeps_the_stored_one(self):
        self.assertIsNone(settings.changed({"CD_REPO": "acme/cd"}, {"CD_REPO": ""}))

    def test_the_same_value_changes_nothing(self):
        self.assertIsNone(settings.changed({"CD_REPO": "acme/cd"}, {"CD_REPO": "acme/cd"}))

    def test_a_new_value(self):
        self.assertEqual(settings.changed({"CD_REPO": "acme/cd"}, {"REGION": "europe-west1"}),
                         {"CD_REPO": "acme/cd", "REGION": "europe-west1"})

    def test_an_unknown_name_is_refused(self):
        with self.assertRaises(ValueError):
            settings.changed({}, {"NOT_A_SETTING": "x"})


class EnvLines(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(settings.env_lines({"B": "2", "A": "1"}), ["A=1", "B=2"])

    def test_a_line_break_is_refused(self):
        with self.assertRaises(ValueError):
            settings.env_lines({"A": "1\nB=2"})


if __name__ == "__main__":
    unittest.main()
