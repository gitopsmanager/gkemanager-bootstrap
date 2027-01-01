# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""The cluster file's check of the general pool's size.

    python3 -m unittest test_create_cluster
"""
import copy
import glob
import json
import os
import unittest

import create_cluster as cc

HERE = os.path.dirname(os.path.abspath(__file__))


def example():
    path = sorted(glob.glob(os.path.join(HERE, "..", "clusters", "examples", "*.json")))[0]
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class MachineCpus(unittest.TestCase):
    def test_read_from_the_name(self):
        for name, cpus in [("e2-standard-2", 2), ("e2-standard-4", 4), ("e2-standard-8", 8), ("n2-highmem-16", 16),
                           ("n2d-standard-4", 4), ("c3-standard-8-lssd", 8), ("t2a-standard-4", 4),
                           ("e2-custom-6-16384", 6), ("n2-custom-2-8192-ext", 2), ("e2-medium", 2), ("e2-small", 2), ("e2-micro", 2),
                           ("f1-micro", 1), ("g1-small", 1), ("custom-2-4096", 2), ("custom-8-32768", 8),
                           ("custom-2-16384-ext", 2)]:
            self.assertEqual(cc.machine_cpus(name), cpus, name)

    def test_a_name_that_does_not_say_is_not_guessed(self):
        self.assertIsNone(cc.machine_cpus("m1-ultramem"))
        self.assertIsNone(cc.machine_cpus("something-else"))


class GeneralPoolSize(unittest.TestCase):
    def errors_for(self, machine_type, pool="general"):
        spec = copy.deepcopy(example())
        spec["node_pools"][pool]["machine_type"] = machine_type
        return [e for e in cc.validate(spec) if "does not fit" in e]

    def test_the_example_passes(self):
        self.assertEqual(cc.validate(example()), [])

    def test_two_cpus_are_refused_with_the_reason(self):
        for m in ("e2-standard-2", "e2-medium", "e2-custom-2-8192"):
            errs = self.errors_for(m)
            self.assertEqual(len(errs), 1, m)
            self.assertIn("e2-standard-4 at the least", errs[0])
            self.assertIn("e2-standard-8 is recommended", errs[0])

    def test_a_shared_core_type_is_refused_as_one(self):
        for m, shown in (("e2-micro", "2 CPUs"), ("e2-small", "2 CPUs"), ("e2-medium", "2 CPUs"),
                         ("f1-micro", "1 CPU,"), ("g1-small", "1 CPU,")):
            errs = self.errors_for(m)
            self.assertEqual(len(errs), 1, m)
            self.assertIn(f"{m} is a shared-core type, given only part of {shown}", errs[0])
            self.assertNotIn(f"{m} has", errs[0])

    def test_a_whole_core_type_says_what_it_has(self):
        self.assertIn("e2-standard-2 has 2 CPUs, and", self.errors_for("e2-standard-2")[0])

    def test_the_older_custom_form_with_no_family_is_read(self):
        self.assertEqual(len(self.errors_for("custom-2-4096")), 1)
        self.assertIn("custom-2-4096 has 2 CPUs", self.errors_for("custom-2-4096")[0])
        self.assertEqual(self.errors_for("custom-4-16384"), [])

    def test_four_and_more_pass(self):
        for m in ("e2-standard-4", "e2-standard-8", "n2-standard-4"):
            self.assertEqual(self.errors_for(m), [], m)

    def test_an_unknown_family_is_not_refused(self):
        self.assertEqual(self.errors_for("m1-ultramem"), [])

    def test_only_general_is_held_to_it(self):
        spec = example()
        others = [p for p in spec["node_pools"] if p != "general"]
        if others:
            self.assertEqual(self.errors_for("e2-standard-2", others[0]), [])


if __name__ == "__main__":
    unittest.main()
