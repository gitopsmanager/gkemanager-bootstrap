#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Tests for scripts/environment.py and scripts/create_cluster.py, against the
example files (shared-services/examples/example.json,
environments/examples/example-dev.json, clusters/examples/example-gce-dev-gke1.json).

    python3 scripts/test_environment.py        (or: python3 -m unittest discover scripts)

Standard library only. Nothing here reaches Google Cloud or GitHub.
"""
import contextlib
import copy
import io
import ipaddress
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import create_cluster  # noqa: E402
import environment as env  # noqa: E402

EXAMPLE = os.path.join(ROOT, "environments", "examples", "example-dev.json")
SCHEMA = os.path.join(ROOT, "environments", "environment.schema.json")
EXAMPLE_SHARED = os.path.join(ROOT, "shared-services", "examples", "example.json")
SHARED_SCHEMA = os.path.join(ROOT, "shared-services", "shared-services.schema.json")
EXAMPLE_CLUSTER = os.path.join(ROOT, "clusters", "examples", "example-gce-dev-gke1.json")

RUNTIME = {"runner_image": "europe-west1-docker.pkg.dev/acme-shared/gom/runner:1",
           "runner_service_account": "gom-runner@acme-shared.iam.gserviceaccount.com",
           "runner_scripts_dir": "/work/core-stack/runner"}
# With the certificate job (the example has it on).
LE_RUNTIME = {"lets_encrypt_service_account": "gom-lets-encrypt@acme-shared.iam.gserviceaccount.com",
              "state_bucket": "acme-shared-gke-clusters"}
FULL_RUNTIME = dict(RUNTIME, **LE_RUNTIME)
TF_SHARED = {"nat_router": {"value": "gom-nat-router"}, "resolver_policy": {"value": "gom-resolver"},
             "runner_worker_pool": {"value": "gom-runner"}, "lets_encrypt_job": {"value": "gom-lets-encrypt"}}
TF_DNS = {"public_name_servers": {"value": ["ns-cloud-a1.googledomains.com.", "ns-cloud-a2.googledomains.com."]}}


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def example():
    return load(EXAMPLE)


def shared_example():
    return load(EXAMPLE_SHARED)


def existing_shared():
    """A shared services file on a network that exists already."""
    doc = shared_example()
    doc["network"] = {"create": False, "network": "acme-vpc", "subnetwork": "acme-shared-services"}
    return doc


def shipped_cluster():
    return load(EXAMPLE_CLUSTER)


def created_network(**kw):
    """A cluster file's network as the create makes it (create true)."""
    net = {"create": True, "project": "acme-network", "network": "gom-vpc", "subnetwork": "example-dev-gke1",
           "pods_range": "example-dev-gke1-pods", "block": "10.81.0.0/19", "nodes_cidr": "10.81.0.0/23",
           "pods_cidr": "10.81.16.0/20"}
    net.update(kw)
    return net


def created_cluster(name="example-dev-gke1", block="10.81.0.0/19", **net):
    """A cluster file as environment.py cluster-file writes it."""
    nodes, pods = env.block_ranges(block)
    doc = shipped_cluster()
    doc.update({"name": name, "project": "acme-dev", "zone_prefix": "dev", "dns_zone": "dev.gcp.acme.com"})
    doc["network"] = created_network(subnetwork=name, pods_range=f"{name}-pods", block=block,
                                     nodes_cidr=str(nodes), pods_cidr=str(pods), **net)
    return doc


def env_args(**kw):
    a = {"cluster": "example-dev-gke1", "kubernetes_version": "1.36", "location": "", "block": "",
         "system_machine_type": "e2-standard-4", "general_machine_type": "e2-standard-8", "node_count": 1}
    a.update(kw)
    return type("Args", (), a)()


def run(argv):
    """main(argv) -> (exit code, what it printed)."""
    out = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out):
        try:
            env.main(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue()


class Refusing(unittest.TestCase):
    def refused(self, fn, *args, **kw):
        """What fn printed before it exited."""
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as caught:
            fn(*args, **kw)
        self.assertEqual(caught.exception.code, 1)
        return out.getvalue()

    def assertAnyIn(self, text, errors):
        self.assertTrue(any(text in e for e in errors), f"{text!r} not in {errors}")

    def assertNoneIn(self, text, errors):
        self.assertFalse(any(text in e for e in errors), f"{text!r} in {errors}")


# ---------------------------------------------------------- shared services
class ValidateShared(Refusing):
    def test_example_is_valid(self):
        self.assertEqual(env.validate_shared(shared_example()), [])

    def test_existing_network_is_valid(self):
        self.assertEqual(env.validate_shared(existing_shared()), [])

    def test_must_be_an_object(self):
        for doc in ([], "x", None, 1):
            self.assertEqual(env.validate_shared(doc), ["must be a JSON object"])

    def test_missing_and_unknown_keys(self):
        doc = shared_example()
        del doc["nat"]
        del doc["runner"]
        doc["extra"] = 1
        self.assertEqual(env.validate_shared(doc), ["unknown keys ['extra']", "missing nat", "missing runner"])

    def test_network_project_is_optional(self):
        doc = shared_example()
        del doc["network_project"]
        self.assertEqual(env.validate_shared(doc), [])

    def test_every_other_key_is_required(self):
        for key in env.SHARED_KEYS - env.SHARED_OPTIONAL_KEYS:
            doc = shared_example()
            del doc[key]
            self.assertEqual(env.validate_shared(doc), [f"missing {key}"])

    def test_bad_names(self):
        for key, value in (("name", "Gom"), ("name", "a" * 21), ("name", "1gom"), ("project", "x"),
                           ("network_project", "Acme Network"), ("region", "europe-west1-b"), ("region", "europe")):
            doc = shared_example()
            doc[key] = value
            errors = env.validate_shared(doc)
            self.assertEqual(len(errors), 1, (key, value, errors))
            self.assertTrue(errors[0].startswith(key + ":"), (key, value, errors))

    def test_network_must_have_a_boolean_create(self):
        for net in ("gom-vpc", None, {}, {"range": "10.80.0.0/12"}, {"create": "yes"}, {"create": 1}):
            doc = shared_example()
            doc["network"] = net
            self.assertEqual(env.validate_shared(doc), ["network: an object with create true or false"], net)

    def test_range(self):
        for rng, ok in (("10.80.0.0/12", True), ("10.0.0.0/8", True), ("10.80.0.0/16", True),
                        ("10.80.0.0/17", False), ("8.0.0.0/8", False), ("nonsense", False),
                        ("10.80.0.1/12", False), ("fd00::/8", False), (None, False), (12, False)):
            for doc in (shared_example(), existing_shared()):
                doc["network"]["range"] = rng
                self.assertEqual(not any(e.startswith("network.range:") for e in env.validate_shared(doc)), ok,
                                 (rng, doc["network"]["create"]))

    def test_created_network_needs_a_range(self):
        doc = shared_example()
        del doc["network"]["range"]
        self.assertEqual(env.validate_shared(doc), ["network.range: required with create true, e.g. 10.80.0.0/12"])

    def test_created_network_needs_a_subnet_cidr(self):
        for cidr, ok in (("10.80.0.0/24", True), ("10.80.0.0/20", True), ("10.80.0.0/26", True),
                         ("10.80.0.0/19", False), ("10.80.0.0/27", False), ("8.8.8.0/24", False),
                         ("nonsense", False), ("10.80.0.1/24", False), (None, False)):
            doc = shared_example()
            if cidr is None:
                del doc["network"]["cidr"]
            else:
                doc["network"]["cidr"] = cidr
            errors = env.validate_shared(doc)
            if ok:
                self.assertEqual(errors, [], cidr)
            else:
                self.assertEqual(len(errors), 1, (cidr, errors))
                self.assertTrue(errors[0].startswith("network.cidr: required with create true"), (cidr, errors))

    def test_subnet_cidr_must_be_inside_the_range(self):
        doc = shared_example()
        doc["network"]["cidr"] = "10.96.0.0/24"
        self.assertEqual(env.validate_shared(doc), ["network.cidr 10.96.0.0/24 is not inside network.range 10.80.0.0/12"])
        # With a bad range the range is the one problem reported.
        doc["network"]["range"] = "nonsense"
        errors = env.validate_shared(doc)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("network.range:"))

    def test_created_network_takes_no_names(self):
        doc = shared_example()
        doc["network"]["network"] = "acme-vpc"
        doc["network"]["subnetwork"] = "acme-shared-services"
        errors = env.validate_shared(doc)
        self.assertEqual(len(errors), 1)
        self.assertIn("network: unknown keys ['network', 'subnetwork'] (with create true", errors[0])

    def test_existing_network_needs_both_names(self):
        for key in ("network", "subnetwork"):
            doc = existing_shared()
            del doc["network"][key]
            errors = env.validate_shared(doc)
            self.assertEqual(len(errors), 1)
            self.assertTrue(errors[0].startswith(f"network.{key}: required with create false"), errors)
            doc["network"][key] = "Not A Name"
            self.assertTrue(env.validate_shared(doc)[0].startswith(f"network.{key}: required with create false"))
        doc = existing_shared()
        doc["network"] = {"create": False}
        self.assertEqual(len(env.validate_shared(doc)), 2)

    def test_existing_network_range_is_optional(self):
        doc = existing_shared()
        self.assertNotIn("range", doc["network"])
        self.assertEqual(env.validate_shared(doc), [])
        doc["network"]["range"] = "10.80.0.0/12"
        self.assertEqual(env.validate_shared(doc), [])

    def test_existing_network_takes_no_cidr(self):
        doc = existing_shared()
        doc["network"]["cidr"] = "10.80.0.0/24"
        errors = env.validate_shared(doc)
        self.assertEqual(len(errors), 1)
        self.assertIn("network: unknown keys ['cidr'] (with create false", errors[0])

    def test_nat_and_resolver_are_switches(self):
        for key in ("nat", "resolver"):
            for value in (True, None, {}, {"create": "true"}):
                doc = shared_example()
                doc[key] = value
                self.assertEqual(env.validate_shared(doc), [f"{key}: an object with create true or false"], value)
            doc = shared_example()
            doc[key] = {"create": False}
            self.assertEqual(env.validate_shared(doc), [])
            doc[key] = {"create": True, "router": "gom-nat-router"}
            self.assertEqual(env.validate_shared(doc), [f"{key}: unknown keys ['router']"])

    def test_runner_must_have_a_boolean_create(self):
        for value in (True, None, {}, {"create": "true", "github_org": "acme"}):
            doc = shared_example()
            doc["runner"] = value
            self.assertEqual(env.validate_shared(doc), ["runner: an object with create true or false"], value)

    def test_runner_unknown_keys(self):
        doc = shared_example()
        doc["runner"]["image"] = "x"
        self.assertEqual(env.validate_shared(doc), ["runner: unknown keys ['image']"])

    def test_runner_needs_the_organization_only_when_made(self):
        for org in (None, "", "-acme", "acme-", "acme corp", "a" * 40):
            doc = shared_example()
            if org is None:
                del doc["runner"]["github_org"]
            else:
                doc["runner"]["github_org"] = org
            errors = env.validate_shared(doc)
            self.assertEqual(len(errors), 1, (org, errors))
            self.assertTrue(errors[0].startswith("runner.github_org: required with create true"), (org, errors))
        doc = shared_example()
        doc["runner"] = {"create": False}
        self.assertEqual(env.validate_shared(doc), [])
        doc["runner"]["github_org"] = "Acme-Corp"
        self.assertEqual(env.validate_shared(doc), [])

    def test_runner_labels(self):
        for labels, ok in ((["gom-gcp-long"], True), (["gom-gcp-long", "gom-gcp-adhoc", "self_hosted.x"], True),
                           ([], False), ("gom-gcp-long", False), ([1], False), (["bad label"], False),
                           (["-x"], False), (["a" * 64], False), (None, False)):
            doc = shared_example()
            doc["runner"]["labels"] = labels
            errors = env.validate_shared(doc)
            if ok:
                self.assertEqual(errors, [], labels)
            else:
                self.assertEqual(len(errors), 1, (labels, errors))
                self.assertTrue(errors[0].startswith("runner.labels:"), (labels, errors))

    def test_runner_cpu_and_memory(self):
        for key, value, ok in (("cpu", "1", True), ("cpu", "8", True), ("cpu", 4, True), ("cpu", "3", False),
                               ("cpu", "16", False), ("cpu", True, False), ("memory", "4Gi", True),
                               ("memory", "512Mi", True), ("memory", "4G", False), ("memory", "0Gi", False),
                               ("memory", 4, False), ("memory", "4 Gi", False)):
            doc = shared_example()
            doc["runner"][key] = value
            errors = env.validate_shared(doc)
            if ok:
                self.assertEqual(errors, [], (key, value))
            else:
                self.assertEqual(len(errors), 1, (key, value, errors))
                self.assertTrue(errors[0].startswith(f"runner.{key}:"), (key, value, errors))

    def test_every_problem_is_listed(self):
        doc = shared_example()
        doc["name"] = "Gom"
        doc["nat"] = {}
        doc["runner"] = {"create": True, "cpu": "3"}
        self.assertEqual(len(env.validate_shared(doc)), 4)


class SharedNetwork(unittest.TestCase):
    def test_made_here_is_named_after_the_file(self):
        self.assertEqual(env.shared_network(shared_example()), {
            "project": "acme-network", "network": "gom-vpc", "subnetwork": "gom-shared-services"})

    def test_one_project_for_everything(self):
        doc = shared_example()
        del doc["network_project"]
        self.assertEqual(env.shared_network(doc)["project"], "acme-shared")

    def test_existing_is_as_named(self):
        self.assertEqual(env.shared_network(existing_shared()), {
            "project": "acme-network", "network": "acme-vpc", "subnetwork": "acme-shared-services"})


class SharedTfvars(Refusing):
    def test_example(self):
        runtime = dict(FULL_RUNTIME, cost_label_name="team", cost_label_value="platform")
        self.assertEqual(env.shared_tfvars(shared_example(), runtime), {
            "shared": {
                "name": "gom", "project": "acme-shared", "network_project": "acme-network", "region": "europe-west1",
                "lets_encrypt": {"create": True, "schedule": "17 3 * * 1"},
                "network": {"create": True, "network": "gom-vpc", "subnetwork": "gom-shared-services",
                            "cidr": "10.80.0.0/24"},
                "nat": {"create": True},
                "resolver": {"create": True},
                "runner": {"create": True, "github_org": "acme", "labels": "gom-gcp-long,gom-gcp-adhoc",
                           "cpu": "2", "memory": "4Gi", "app_secret": "gom-runner-github-app"},
            },
            "runtime": dict(runtime),
        })

    def test_existing_network_has_no_cidr(self):
        net = env.shared_tfvars(existing_shared(), FULL_RUNTIME)["shared"]["network"]
        self.assertEqual(net, {"create": False, "network": "acme-vpc", "subnetwork": "acme-shared-services", "cidr": ""})

    def test_network_project_defaults_to_the_project(self):
        doc = shared_example()
        del doc["network_project"]
        self.assertEqual(env.shared_tfvars(doc, FULL_RUNTIME)["shared"]["network_project"], "acme-shared")

    def test_runner_as_the_file_sizes_it(self):
        doc = shared_example()
        doc["runner"].update({"labels": ["acme-long"], "cpu": 4, "memory": "8Gi"})
        runner = env.shared_tfvars(doc, FULL_RUNTIME)["shared"]["runner"]
        self.assertEqual((runner["labels"], runner["cpu"], runner["memory"]), ("acme-long", "4", "8Gi"))

    def test_runner_needs_the_workflows_values(self):
        out = self.refused(env.shared_tfvars, shared_example(), {})
        self.assertIn("runner.create is true but there is no runner_image, runner_service_account, "
                      "runner_scripts_dir", out)
        for key in RUNTIME:
            runtime = dict(FULL_RUNTIME)
            runtime[key] = ""
            out = self.refused(env.shared_tfvars, shared_example(), runtime)
            self.assertIn(f"there is no {key}:", out)

    def test_lets_encrypt_needs_its_values(self):
        for key in LE_RUNTIME:
            runtime = dict(FULL_RUNTIME)
            runtime[key] = ""
            out = self.refused(env.shared_tfvars, shared_example(), runtime)
            self.assertIn(f"lets_encrypt.create is true but there is no {key}:", out)
        doc = shared_example()
        del doc["lets_encrypt"]
        out = env.shared_tfvars(doc, RUNTIME)
        self.assertEqual(out["shared"]["lets_encrypt"], {"create": False, "schedule": "17 3 * * 1"})
        doc["lets_encrypt"] = {"create": True, "schedule": "5 4 * * 2"}
        self.assertEqual(env.shared_tfvars(doc, FULL_RUNTIME)["shared"]["lets_encrypt"]["schedule"], "5 4 * * 2")

    def test_lets_encrypt_switch_is_checked(self):
        for bad, said in (({"create": "yes"}, "lets_encrypt: an object with create true or false"),
                          ({"create": True, "email": "x"}, "lets_encrypt: unknown keys ['email']"),
                          ({"create": True, "schedule": "weekly"}, "lets_encrypt.schedule: a cron line")):
            doc = shared_example()
            doc["lets_encrypt"] = bad
            self.assertTrue(any(said in e for e in env.validate_shared(doc)), bad)

    def test_no_runner_needs_none_of_them(self):
        doc = shared_example()
        doc["runner"] = {"create": False}
        doc["lets_encrypt"] = {"create": False}
        out = env.shared_tfvars(doc, {})
        self.assertEqual(out["shared"]["runner"], {
            "create": False, "github_org": "", "labels": "gom-gcp-long,gom-gcp-adhoc", "cpu": "2", "memory": "4Gi",
            "app_secret": "gom-runner-github-app"})
        self.assertEqual(out["runtime"], {"cost_label_name": "", "cost_label_value": "", "runner_image": "",
                                          "runner_service_account": "", "runner_scripts_dir": "",
                                          "lets_encrypt_service_account": "", "state_bucket": ""})


class SharedRecord(unittest.TestCase):
    def test_example(self):
        rec = env.shared_record(shared_example(), TF_SHARED, ["10.81.0.2", "10.80.0.2"])
        self.assertEqual(rec, {
            "cloud": "gcp", "name": "gom", "project": "acme-shared", "network_project": "acme-network",
            "region": "europe-west1",
            "network": {"created": True, "network": "gom-vpc", "subnetwork": "gom-shared-services",
                        "range": "10.80.0.0/12", "cidr": "10.80.0.0/24"},
            "nat": {"created": True, "router": "gom-nat-router"},
            "resolver": {"created": True, "policy": "gom-resolver", "addresses": ["10.80.0.2", "10.81.0.2"]},
            "runner": {"created": True, "worker_pool": "gom-runner", "github_org": "acme",
                       "labels": ["gom-gcp-long", "gom-gcp-adhoc"]},
            "lets_encrypt": {"created": True, "job": "gom-lets-encrypt", "schedule": "17 3 * * 1"},
        })

    def test_nothing_made(self):
        doc = existing_shared()
        for k in ("nat", "resolver", "runner", "lets_encrypt"):
            doc[k] = {"create": False}
        self.assertEqual(env.shared_record(doc, {}), {
            "cloud": "gcp", "name": "gom", "project": "acme-shared", "network_project": "acme-network",
            "region": "europe-west1",
            "network": {"created": False, "network": "acme-vpc", "subnetwork": "acme-shared-services"},
            "nat": {"created": False}, "resolver": {"created": False}, "runner": {"created": False},
            "lets_encrypt": {"created": False},
        })

    def test_existing_network_keeps_its_range(self):
        doc = existing_shared()
        doc["network"]["range"] = "10.80.0.0/12"
        self.assertEqual(env.shared_record(doc, TF_SHARED)["network"]["range"], "10.80.0.0/12")

    def test_resolver_without_addresses_and_plain_outputs(self):
        rec = env.shared_record(shared_example(), {"nat_router": "gom-nat-router"})
        self.assertEqual(rec["resolver"], {"created": True, "policy": {}, "addresses": []})
        self.assertEqual(rec["nat"]["router"], "gom-nat-router")

    def test_runner_labels_as_the_file_names_them(self):
        doc = shared_example()
        doc["runner"]["labels"] = ["acme-long"]
        self.assertEqual(env.shared_record(doc, TF_SHARED)["runner"]["labels"], ["acme-long"])


class SharedGuard(unittest.TestCase):
    def test_nothing_depends_on_a_new_network(self):
        clusters = {"example-gce-dev-gke1.json": shipped_cluster()}
        self.assertEqual(env.shared_dependents(shared_example(), clusters, {}), [])

    def test_a_cluster_on_the_network(self):
        found = env.shared_dependents(shared_example(), {"example-dev-gke1.json": created_cluster()}, {})
        self.assertEqual(found, ["clusters/example-dev-gke1.json is on network gom-vpc"])

    def test_same_network_name_in_another_project_is_not_ours(self):
        c = created_cluster()
        c["network"]["project"] = "acme-other"
        self.assertEqual(env.shared_dependents(shared_example(), {"other.json": c}, {}), [])

    def test_a_cluster_naming_no_network_project_is_in_its_own(self):
        doc = existing_shared()
        del doc["network_project"]
        c = shipped_cluster()
        c["network"]["network"] = "acme-vpc"
        self.assertEqual(env.shared_dependents(doc, {"c.json": c}, {}), [])
        c["project"] = "acme-shared"
        self.assertEqual(env.shared_dependents(doc, {"c.json": c}, {}), ["clusters/c.json is on network acme-vpc"])

    def test_a_cluster_file_without_a_network_object(self):
        self.assertEqual(env.shared_dependents(shared_example(), {"c.json": {"name": "c", "network": "gom-vpc"}}, {}), [])

    def test_a_recorded_private_zone(self):
        spec = example()
        records = {"example-dev.outputs.json": env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", TF_DNS))}
        found = env.shared_dependents(shared_example(), {}, records)
        self.assertEqual(len(found), 1)
        self.assertIn("environments/example-dev.outputs.json still records the private zone dev-gcp-private", found[0])
        self.assertIn("environment-dns with action destroy first", found[0])

    def test_an_existing_private_zone_is_not_ours(self):
        spec = example()
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "acme-private"}
        records = {"a.outputs.json": env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", TF_DNS)),
                   "b.outputs.json": None, "c.outputs.json": {"dns": {"private_zone": None}}}
        self.assertEqual(env.shared_dependents(shared_example(), {}, records), [])


# -------------------------------------------------------------- environment
class Validate(Refusing):
    def test_example_is_valid(self):
        self.assertEqual(env.validate(example()), [])

    def test_example_agrees_with_the_shared_example(self):
        self.assertEqual(env.validate(example(), shared=shared_example()), [])
        self.assertEqual(env.validate(example(), shared=existing_shared()), [])

    def test_example_name_is_not_its_file_name(self):
        # The workflows' environment input is the file's stem; name inside
        # names the resources and the zone.
        self.assertEqual(example()["name"], "dev")
        self.assertEqual(os.path.basename(EXAMPLE), "example-dev.json")

    def test_zone_name(self):
        self.assertEqual(env.dns_name(example()), "dev.gcp.acme.com")

    def test_must_be_an_object(self):
        for doc in ([], "x", None):
            self.assertEqual(env.validate(doc), ["must be a JSON object"])

    def test_missing_and_unknown_keys(self):
        spec = example()
        del spec["dns"]
        del spec["region"]
        spec["extra"] = 1
        self.assertEqual(env.validate(spec), ["unknown keys ['extra']", "missing dns", "missing region"])

    def test_nat_is_the_shared_services_files(self):
        spec = example()
        spec["nat"] = {"create": True}
        errors = env.validate(spec)
        self.assertEqual(len(errors), 1)
        self.assertIn("unknown keys ['nat'] (nat is the shared services file's now", errors[0])

    def test_bad_names(self):
        for key, value in (("name", "Dev"), ("name", "a" * 21), ("domain", "acme"), ("project", "x"),
                           ("region", "europe-west1-b")):
            spec = example()
            spec[key] = value
            errors = env.validate(spec)
            self.assertEqual(len(errors), 1, (key, value, errors))
            self.assertTrue(errors[0].startswith(key + ":"), (key, value))

    def test_network_is_optional(self):
        spec = example()
        del spec["network"]
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.validate(spec, shared=shared_example(), others={"other.json": example()}), [])

    def test_network_must_be_an_object(self):
        for net in ("10.81.0.0/16", None, ["10.81.0.0/16"]):
            spec = example()
            spec["network"] = net
            self.assertEqual(env.validate(spec), ["network: an object with cidr"], net)

    def test_cidr(self):
        for cidr, ok in (("10.81.0.0/16", True), ("10.0.0.0/8", True), ("192.168.0.0/19", True),
                         ("172.16.0.0/12", True), ("10.81.0.0/20", False), ("10.81.0.0/24", False),
                         ("8.8.0.0/16", False), ("10.0.0.0/7", False), ("10.81.1.0/16", False),
                         ("fd00::/16", False), ("nonsense", False), (None, False)):
            spec = example()
            if cidr is None:
                del spec["network"]["cidr"]
            else:
                spec["network"]["cidr"] = cidr
            errors = env.validate(spec)
            if ok:
                self.assertEqual(errors, [], cidr)
            else:
                self.assertEqual(len(errors), 1, (cidr, errors))
                self.assertTrue(errors[0].startswith("network.cidr:"), (cidr, errors))

    def test_cidr_prefix_bounds(self):
        spec = example()
        spec["network"]["cidr"] = "10.81.0.0/19"
        self.assertEqual(env.validate(spec), [])
        spec["network"]["cidr"] = "10.81.0.0/20"
        self.assertAnyIn("network.cidr: between a /8 and a /19", env.validate(spec))
        spec["network"]["cidr"] = "8.0.0.0/8"
        self.assertEqual(env.validate(spec), ["network.cidr: a private IPv4 range, e.g. 10.81.0.0/16"])

    def test_network_takes_only_a_cidr(self):
        # The old shape: create, and the names of an existing network.
        spec = example()
        spec["network"]["create"] = True
        errors = env.validate(spec)
        self.assertEqual(len(errors), 1)
        self.assertIn("network: unknown keys ['create'] (only cidr", errors[0])
        spec["network"] = {"create": False, "network": "acme-vpc", "subnetwork": "gke-dev"}
        errors = env.validate(spec)
        self.assertAnyIn("network: unknown keys ['create', 'network', 'subnetwork']", errors)
        self.assertAnyIn("network.cidr: a private IPv4 range", errors)

    def test_dns_needs_both_zones(self):
        for dns in ({}, {"public_zone": {"create": True}}, None,
                    {"public_zone": {"create": True}, "private_zone": {"create": True}, "extra": 1}):
            spec = example()
            spec["dns"] = dns
            self.assertEqual(env.validate(spec), ["dns: an object with public_zone and private_zone"], dns)

    def test_no_zones(self):
        spec = example()
        spec["dns"] = {"public_zone": {"create": False}, "private_zone": {"create": False}}
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.zone_names(spec), {"public": None, "private": None})

    def test_made_zones(self):
        self.assertEqual(env.zone_names(example()), {
            "public": {"managed_zone": "dev-gcp-public", "project": "acme-dev"},
            "private": {"managed_zone": "dev-gcp-private", "project": "acme-dev"}})

    def test_existing_zone(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "acme-public", "project": "acme-shared"}
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.zone_names(spec)["public"], {"managed_zone": "acme-public", "project": "acme-shared"})
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "acme-public"}
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.zone_names(spec)["public"], {"managed_zone": "acme-public", "project": "acme-dev"})

    def test_existing_zone_names(self):
        spec = example()
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "dev.gcp.acme.com"}
        self.assertEqual(env.validate(spec),
                         ["dns.private_zone.managed_zone: the existing zone's Cloud DNS name (not its DNS name)"])
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "acme-private", "project": "X"}
        self.assertEqual(env.validate(spec), ["dns.private_zone.project: not a Google Cloud project ID: 'X'"])
        spec["dns"]["private_zone"] = {"create": False, "project": "acme-shared"}
        self.assertEqual(env.validate(spec), ["dns.private_zone.project: only with managed_zone"])
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "acme-private", "name_servers": []}
        self.assertEqual(env.validate(spec), ["dns.private_zone: unknown keys ['name_servers']"])

    def test_created_zone_takes_no_name(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": True, "managed_zone": "acme-public"}
        errors = env.validate(spec)
        self.assertEqual(len(errors), 1)
        self.assertIn("dns.public_zone: unknown keys ['managed_zone'] (managed_zone and project name an existing "
                      "zone", errors[0])

    def test_switches_must_be_booleans(self):
        for kind in ("public_zone", "private_zone"):
            for value in ({"create": "yes"}, {}, True, None):
                spec = example()
                spec["dns"][kind] = value
                self.assertEqual(env.validate(spec), [f"dns.{kind}: an object with create true or false"], value)

    # ---- against the shared services file
    def test_region_must_be_the_shared_services_region(self):
        spec = example()
        spec["region"] = "europe-west4"
        errors = env.validate(spec, shared=shared_example())
        self.assertEqual(len(errors), 1)
        self.assertIn("region: europe-west4 is not the shared services region europe-west1", errors[0])
        # Alone, any region will do.
        self.assertEqual(env.validate(spec), [])

    def test_region_on_an_existing_network(self):
        spec = example()
        spec["region"] = "europe-west4"
        # The one NAT is made in the shared services region.
        self.assertAnyIn("is not the shared services region", env.validate(spec, shared=existing_shared()))
        # Nothing made there: the environment may be anywhere.
        doc = existing_shared()
        doc["nat"] = {"create": False}
        self.assertEqual(env.validate(spec, shared=doc), [])
        # A made network without a NAT still has its one subnet there.
        doc = shared_example()
        doc["nat"] = {"create": False}
        self.assertAnyIn("is not the shared services region", env.validate(spec, shared=doc))

    def test_cidr_must_be_inside_the_networks_range(self):
        spec = example()
        spec["network"]["cidr"] = "10.96.0.0/16"
        errors = env.validate(spec, shared=shared_example())
        self.assertEqual(len(errors), 1)
        self.assertIn("network.cidr 10.96.0.0/16 is not inside the network's range 10.80.0.0/12 "
                      "(shared-services/shared-services.json, network.range)", errors[0])
        doc = existing_shared()
        doc["network"]["range"] = "10.80.0.0/12"
        self.assertAnyIn("is not inside the network's range", env.validate(spec, shared=doc))
        # An existing network that names no range: nothing to be inside of.
        self.assertEqual(env.validate(spec, shared=existing_shared()), [])

    def test_cidr_must_not_overlap_the_shared_services_subnet(self):
        spec = example()
        spec["network"]["cidr"] = "10.80.0.0/16"
        self.assertEqual(env.validate(spec, shared=shared_example()),
                         ["network.cidr 10.80.0.0/16 overlaps the shared services subnet 10.80.0.0/24"])
        doc = shared_example()
        doc["network"]["cidr"] = "10.81.255.0/24"
        self.assertEqual(env.validate(example(), shared=doc),
                         ["network.cidr 10.81.0.0/16 overlaps the shared services subnet 10.81.255.0/24"])

    def test_no_cidr_nothing_to_compare(self):
        spec = example()
        del spec["network"]
        spec["region"] = "europe-west4"
        errors = env.validate(spec, shared=shared_example(), others={"other.json": example()})
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("region:"))

    def test_own_problems_come_before_the_comparison(self):
        spec = example()
        spec["name"] = "Dev"
        spec["region"] = "europe-west4"
        errors = env.validate(spec, shared=shared_example(), others={"other.json": example()})
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("name:"))

    # ---- against the other environment files
    def test_overlap_with_another_environment(self):
        other = example()
        other["network"]["cidr"] = "10.81.128.0/17"
        self.assertEqual(env.validate(example(), others={"example-prod.json": other}),
                         ["network.cidr 10.81.0.0/16 overlaps 10.81.128.0/17 in environments/example-prod.json"])
        bigger = example()
        bigger["network"]["cidr"] = "10.80.0.0/15"
        errors = env.validate(example(), shared=shared_example(), others={"b.json": bigger, "a.json": other})
        self.assertEqual([e.rsplit("/", 1)[1] for e in errors], ["a.json", "b.json"])

    def test_no_overlap_with_another_environment(self):
        other = example()
        other["network"]["cidr"] = "10.82.0.0/16"
        norange = example()
        del norange["network"]
        others = {"example-prod.json": other, "norange.json": norange, "empty.json": {}, "null.json": None,
                  "list.json": [], "bad.json": {"network": {"cidr": "nonsense"}}, "none.json": {"network": None}}
        self.assertEqual(env.validate(example(), others=others), [])
        self.assertEqual(env.validate(example(), shared=shared_example(), others=others), [])

    def test_an_older_environment_file_still_holds_its_range(self):
        old = {"name": "old", "network": {"create": True, "cidr": "10.81.0.0/20"}, "nat": {"create": True}}
        self.assertAnyIn("overlaps 10.81.0.0/20 in environments/old.json", env.validate(example(), others={"old.json": old}))

    def test_another_file_whose_network_is_not_an_object(self):
        # BUG (scripts/environment.py, validate, the `theirs = ...` line of the
        # loop over others): another environment file whose network is a
        # string or a list ends in AttributeError ('str' object has no
        # attribute 'get') instead of being skipped, so one malformed file
        # stops every other environment's validation with a traceback.
        self.assertEqual(env.validate(example(), others={"other.json": {"network": "10.82.0.0/16"}}), [])


class DnsProject(unittest.TestCase):
    def test_the_zone_external_dns_writes(self):
        spec = example()
        self.assertEqual(env.dns_project(spec), "acme-dev")
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "acme-private", "project": "acme-shared"}
        self.assertEqual(env.dns_project(spec), "acme-shared")
        spec["dns"]["private_zone"] = {"create": False}
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "acme-public", "project": "acme-network"}
        self.assertEqual(env.dns_project(spec), "acme-network")
        spec["dns"]["public_zone"] = {"create": False}
        self.assertEqual(env.dns_project(spec), "acme-dev")


class Schema(unittest.TestCase):
    """The schemas are for editors; the script is the check. They must agree
    on the keys and the patterns."""

    def setUp(self):
        self.schema = load(SCHEMA)
        self.shared = load(SHARED_SCHEMA)

    def test_top_level_keys(self):
        self.assertEqual(set(self.schema["properties"]), env.SPEC_KEYS)
        self.assertEqual(set(self.schema["required"]), env.SPEC_KEYS - env.OPTIONAL_KEYS)
        self.assertFalse(self.schema["additionalProperties"])
        self.assertLessEqual(set(example()), env.SPEC_KEYS)

    def test_network_keys(self):
        net = self.schema["properties"]["network"]
        self.assertEqual(set(net["properties"]), env.ENV_NETWORK_KEYS)
        self.assertEqual(net["required"], ["cidr"])
        self.assertFalse(net["additionalProperties"])

    def test_zone_keys(self):
        created, existing = self.schema["$defs"]["zone"]["oneOf"]
        self.assertEqual(set(created["properties"]), env.ZONE_CREATE_KEYS)
        self.assertEqual(set(existing["properties"]), env.ZONE_EXISTING_KEYS)
        self.assertEqual(set(self.schema["properties"]["dns"]["properties"]), env.DNS_KEYS)
        self.assertEqual(set(self.schema["properties"]["dns"]["required"]), env.DNS_KEYS)

    def test_patterns(self):
        props = self.schema["properties"]
        self.assertEqual(props["name"]["pattern"], env.NAME_RE.pattern)
        self.assertEqual(props["domain"]["pattern"], env.DOMAIN_RE.pattern)
        self.assertEqual(props["project"]["pattern"], env.PROJECT_RE.pattern)
        self.assertEqual(props["region"]["pattern"], env.REGION_RE.pattern)
        self.assertEqual(self.schema["$defs"]["resource_name"]["pattern"], env.RESOURCE_RE.pattern)

    def test_shared_top_level_keys(self):
        self.assertEqual(set(self.shared["properties"]), env.SHARED_KEYS)
        self.assertEqual(set(self.shared["required"]), env.SHARED_KEYS - env.SHARED_OPTIONAL_KEYS)
        self.assertFalse(self.shared["additionalProperties"])
        self.assertLessEqual(set(shared_example()), env.SHARED_KEYS)

    def test_shared_network_keys(self):
        created, existing = self.shared["properties"]["network"]["oneOf"]
        self.assertEqual(set(created["properties"]), env.SHARED_NETWORK_CREATE_KEYS)
        self.assertEqual(set(created["required"]), env.SHARED_NETWORK_CREATE_KEYS)
        self.assertEqual(set(existing["properties"]), env.SHARED_NETWORK_EXISTING_KEYS)
        self.assertEqual(set(existing["required"]), env.SHARED_NETWORK_EXISTING_KEYS - {"range"})

    def test_shared_switch_and_runner_keys(self):
        self.assertEqual(set(self.shared["$defs"]["switch"]["properties"]), env.SWITCH_KEYS)
        for k in ("nat", "resolver"):
            self.assertEqual(self.shared["properties"][k]["$ref"], "#/$defs/switch")
        runner = self.shared["properties"]["runner"]
        self.assertEqual(set(runner["properties"]), env.RUNNER_KEYS)
        self.assertEqual(runner["required"], ["create"])
        self.assertEqual(runner["then"]["required"], ["github_org"])
        self.assertEqual(runner["then"]["properties"]["github_org"]["pattern"], env.ORG_RE.pattern)
        self.assertEqual(runner["properties"]["labels"]["items"]["pattern"], env.LABEL_RE.pattern)
        self.assertEqual(runner["properties"]["labels"]["default"], env.RUNNER_LABELS)

    def test_shared_patterns(self):
        props = self.shared["properties"]
        self.assertEqual(props["name"]["pattern"], env.NAME_RE.pattern)
        self.assertEqual(props["project"]["pattern"], env.PROJECT_RE.pattern)
        self.assertEqual(props["network_project"]["pattern"], env.PROJECT_RE.pattern)
        self.assertEqual(props["region"]["pattern"], env.REGION_RE.pattern)
        self.assertEqual(self.shared["$defs"]["resource_name"]["pattern"], env.RESOURCE_RE.pattern)


class Tfvars(Refusing):
    def test_dns_unit(self):
        doc = env.unit_tfvars(example(), "dns", shared_example(), {"cost_label_name": "team", "cost_label_value": "platform"})
        self.assertEqual(doc, {
            "environment": {
                "name": "dev", "project": "acme-dev", "dns_name": "dev.gcp.acme.com",
                "public_zone": {"create": True, "managed_zone": "dev-gcp-public"},
                "private_zone": {"create": True, "managed_zone": "dev-gcp-private"},
                "network": "gom-vpc", "network_project": "acme-network"},
            "runtime": {"cost_label_name": "team", "cost_label_value": "platform"}})

    def test_runtime_defaults(self):
        self.assertEqual(env.unit_tfvars(example(), "dns", shared_example(), {"other": 1})["runtime"],
                         {"cost_label_name": "", "cost_label_value": ""})

    def test_private_zone_on_an_existing_network(self):
        doc = existing_shared()
        del doc["network_project"]
        e = env.unit_tfvars(example(), "dns", doc, {})["environment"]
        self.assertEqual((e["network"], e["network_project"]), ("acme-vpc", "acme-shared"))

    def test_private_zone_needs_the_shared_services_file(self):
        out = self.refused(env.unit_tfvars, example(), "dns", None, {}, stem="example-dev")
        self.assertIn("dns.private_zone.create is true in environments/example-dev.json, and there is no "
                      "shared-services/shared-services.json", out)
        # Without the stem the message names the environment.
        self.assertIn("environments/dev.json", self.refused(env.unit_tfvars, example(), "dns", None, {}))

    def test_no_private_zone_no_network(self):
        spec = example()
        spec["dns"]["private_zone"] = {"create": False}
        for shared in (shared_example(), None):
            e = env.unit_tfvars(spec, "dns", shared, {})["environment"]
            self.assertEqual((e["network"], e["network_project"]), ("", ""))
            self.assertEqual(e["private_zone"], {"create": False, "managed_zone": ""})

    def test_existing_zones_are_named(self):
        spec = example()
        spec["dns"] = {"public_zone": {"create": False, "managed_zone": "acme-public", "project": "acme-shared"},
                       "private_zone": {"create": False, "managed_zone": "acme-private"}}
        e = env.unit_tfvars(spec, "dns", None, {})["environment"]
        self.assertEqual(e["public_zone"], {"create": False, "managed_zone": "acme-public"})
        self.assertEqual(e["private_zone"], {"create": False, "managed_zone": "acme-private"})
        self.assertEqual(e["network"], "")


class Record(unittest.TestCase):
    TF_DNS = TF_DNS

    def test_dns_section(self):
        rec = env.unit_record(example(), "dns", self.TF_DNS)
        self.assertEqual(rec, {
            "dns_zone": "dev.gcp.acme.com",
            "public_zone": {"created": True, "managed_zone": "dev-gcp-public", "project": "acme-dev",
                            "name_servers": self.TF_DNS["public_name_servers"]["value"]},
            "private_zone": {"created": True, "managed_zone": "dev-gcp-private", "project": "acme-dev"}})

    def test_dns_section_without_outputs(self):
        self.assertEqual(env.unit_record(example(), "dns", {})["public_zone"]["name_servers"], [])

    def test_existing_and_absent_zones(self):
        spec = example()
        spec["dns"] = {"public_zone": {"create": False, "managed_zone": "acme-public", "project": "acme-shared"},
                       "private_zone": {"create": False}}
        self.assertEqual(env.unit_record(spec, "dns", self.TF_DNS), {
            "dns_zone": "dev.gcp.acme.com",
            "public_zone": {"created": False, "managed_zone": "acme-public", "project": "acme-shared"},
            "private_zone": None})

    def test_tf_value(self):
        self.assertEqual(env.tf_value({"a": {"value": [1]}}, "a"), [1])
        self.assertEqual(env.tf_value({"a": "plain"}, "a"), "plain")
        self.assertEqual(env.tf_value({}, "a"), {})

    def test_section_is_merged_and_taken_out(self):
        spec = example()
        doc = env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", self.TF_DNS))
        self.assertEqual(sorted(doc), ["cloud", "dns", "name", "project", "region"])
        self.assertEqual((doc["cloud"], doc["name"], doc["project"], doc["region"]),
                         ("gcp", "dev", "acme-dev", "europe-west1"))
        doc = env.merge_record(spec, doc, "dns", None)
        self.assertEqual(sorted(doc), ["cloud", "name", "project", "region"])
        self.assertEqual(env.merge_record(spec, None, "dns", None), doc)

    def test_an_old_network_section_is_dropped(self):
        spec = example()
        old = {"cloud": "gcp", "name": "dev", "project": "acme-old", "region": "europe-west1",
               "network": {"created": True, "network": "dev-vpc", "subnetwork": "dev-gke"},
               "dns": {"dns_zone": "dev.gcp.acme.com"}, "kept": 1}
        before = copy.deepcopy(old)
        doc = env.merge_record(spec, old, "dns", {"dns_zone": "new"})
        self.assertNotIn("network", doc)
        self.assertEqual(doc["dns"], {"dns_zone": "new"})
        self.assertEqual(doc["project"], "acme-dev")
        self.assertEqual(doc["kept"], 1)
        self.assertEqual(old, before, "the record passed in is not changed")
        self.assertNotIn("network", env.merge_record(spec, old, "dns", None))


class Guard(unittest.TestCase):
    def cluster(self):
        """A cluster file as the create writes it from an environment."""
        return env.cluster_spec(example(), shared_example(), env_args(), {})

    def test_nothing_depends_on_a_new_environment(self):
        others = {"example-gce-dev-gke1.json": shipped_cluster()}
        self.assertEqual(env.dependents(example(), "dns", {}, others), [])
        self.assertEqual(env.dependents(example(), "dns", {}, {}), [])

    def test_a_cluster_on_the_zone(self):
        found = env.dependents(example(), "dns", {}, {"example-dev-gke1.json": self.cluster()})
        self.assertEqual(found, ["clusters/example-dev-gke1.json uses the zone dev.gcp.acme.com"])

    def test_a_zone_written_with_its_dot(self):
        c = self.cluster()
        c["dns_zone"] += "."
        self.assertEqual(len(env.dependents(example(), "dns", {}, {"a.json": c, "b.json": {"name": "b"}})), 1)

    def test_extra_records(self):
        zone = "dev.gcp.acme.com"
        sets = [
            {"name": zone + ".", "type": "NS"},
            {"name": zone + ".", "type": "SOA"},
            {"name": "argocd." + zone + ".", "type": "A"},
            {"name": "_acme-challenge." + zone + ".", "type": "TXT"},
            {"name": "sub." + zone + ".", "type": "NS"},
        ]
        self.assertEqual(env.extra_records(sets, zone), [
            f"argocd.{zone}. A", f"_acme-challenge.{zone}. TXT", f"sub.{zone}. NS"])
        self.assertEqual(env.extra_records(sets, zone + "."), env.extra_records(sets, zone))
        self.assertEqual(env.extra_records(sets[:2], zone), [])
        self.assertEqual(env.extra_records([], zone), [])
        self.assertEqual(env.extra_records(None, zone), [])


class Blocks(Refusing):
    def test_block_ranges(self):
        nodes, pods = env.block_ranges("10.81.0.0/19")
        self.assertEqual((str(nodes), str(pods)), ("10.81.0.0/23", "10.81.16.0/20"))
        nodes, pods = env.block_ranges(ipaddress.ip_network("10.81.224.0/19"))
        self.assertEqual((str(nodes), str(pods)), ("10.81.224.0/23", "10.81.240.0/20"))
        self.assertFalse(nodes.overlaps(pods))

    def test_block_services(self):
        # The block's second /22: inside it, apart from the nodes and the pods.
        for block in ("10.81.0.0/19", "10.81.224.0/19"):
            nodes, pods = env.block_ranges(block)
            services = env.block_services(block)
            self.assertEqual(services.prefixlen, 22)
            self.assertTrue(services.subnet_of(ipaddress.ip_network(block)))
            self.assertFalse(services.overlaps(nodes) or services.overlaps(pods))
        self.assertEqual(str(env.block_services("10.81.0.0/19")), "10.81.4.0/22")

    def test_taken_ranges(self):
        clusters = {"b.json": created_cluster("b", "10.81.32.0/19"),
                    "a.json": created_cluster("a", "10.81.0.0/19", services_cidr="10.81.4.0/22"),
                    "existing.json": shipped_cluster(), "odd.json": {"network": "x"}}
        self.assertEqual([(f, str(r)) for f, r in env.taken_ranges(clusters)], [
            ("a.json", "10.81.0.0/19"), ("a.json", "10.81.0.0/23"), ("a.json", "10.81.16.0/20"),
            ("a.json", "10.81.4.0/22"),
            ("b.json", "10.81.32.0/19"), ("b.json", "10.81.32.0/23"), ("b.json", "10.81.48.0/20")])
        self.assertEqual(env.taken_ranges({}), [])

    def test_first_free_block(self):
        self.assertEqual(str(env.next_block("10.81.0.0/16", [])), "10.81.0.0/19")
        taken = env.taken_ranges({"a.json": created_cluster("a", "10.81.0.0/19")})
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken)), "10.81.32.0/19")
        # A gap is filled before the range grows.
        taken = env.taken_ranges({"a.json": created_cluster("a", "10.81.0.0/19"),
                                  "c.json": created_cluster("c", "10.81.64.0/19")})
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken)), "10.81.32.0/19")

    def test_any_part_of_a_block_holds_it(self):
        taken = [("hand.json", ipaddress.ip_network("10.81.40.0/24"))]
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken)), "10.81.0.0/19")
        taken.append(("wide.json", ipaddress.ip_network("10.81.0.0/18")))
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken)), "10.81.64.0/19")

    def test_ranges_of_other_environments_do_not_count(self):
        taken = env.taken_ranges({"a.json": created_cluster("a", "10.82.0.0/19")})
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken)), "10.81.0.0/19")

    def test_asked_for_block(self):
        taken = env.taken_ranges({"a.json": created_cluster("a", "10.81.0.0/19")})
        self.assertEqual(str(env.next_block("10.81.0.0/16", taken, "10.81.96.0/19")), "10.81.96.0/19")
        self.assertEqual(str(env.next_block("10.81.0.0/16", [], "")), "10.81.0.0/19")

    def test_asked_for_block_must_be_a_19_of_the_range(self):
        for wanted in ("10.81.0.0/20", "10.81.0.0/18", "10.82.0.0/19", "10.81.1.0/19", "nonsense", "fd00::/19"):
            out = self.refused(env.next_block, "10.81.0.0/16", [], wanted)
            self.assertIn(f"block {wanted!r} is not a /19 inside the environment's range 10.81.0.0/16", out)

    def test_asked_for_block_is_taken(self):
        taken = env.taken_ranges({"b.json": created_cluster("b", "10.81.0.0/19"),
                                  "a.json": {"network": {"block": "10.81.0.0/18"}}})
        out = self.refused(env.next_block, "10.81.0.0/16", taken, "10.81.0.0/19")
        self.assertIn("block 10.81.0.0/19 is taken: it overlaps the ranges of clusters/a.json, clusters/b.json", out)

    def test_exhausted(self):
        taken = env.taken_ranges({f"c{i}.json": created_cluster(f"c{i}", f"10.81.{i * 32}.0/19") for i in range(8)})
        out = self.refused(env.next_block, "10.81.0.0/16", taken)
        self.assertIn("The environment's range 10.81.0.0/16 has no free /19 left", out)
        # The smallest range an environment may have holds one cluster.
        self.assertEqual(str(env.next_block("10.81.0.0/19", [])), "10.81.0.0/19")
        self.assertIn("has no free /19 left", self.refused(env.next_block, "10.81.0.0/19", taken[:1]))

    def test_a_16_holds_eight_clusters(self):
        clusters = {}
        for i in range(8):
            block = env.next_block("10.81.0.0/16", env.taken_ranges(clusters))
            clusters[f"c{i}.json"] = created_cluster(f"c{i}", str(block))
        self.assertEqual(len({c["network"]["block"] for c in clusters.values()}), 8)
        self.refused(env.next_block, "10.81.0.0/16", env.taken_ranges(clusters))


class ClusterFile(Refusing):
    def test_satisfies_the_creates_validation(self):
        cluster = env.cluster_spec(example(), shared_example(), env_args(), {}, stem="example-dev")
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual(cluster, {
            "name": "example-dev-gke1", "project": "acme-dev", "location": "europe-west1", "zone_prefix": "dev",
            "dns_zone": "dev.gcp.acme.com", "dns_project": "acme-dev", "kubernetes_version": "1.36",
            "network": {"create": True, "project": "acme-network", "network": "gom-vpc",
                        "subnetwork": "example-dev-gke1", "pods_range": "example-dev-gke1-pods",
                        "block": "10.81.0.0/19", "nodes_cidr": "10.81.0.0/23", "pods_cidr": "10.81.16.0/20",
                        "services_cidr": "10.81.4.0/22"},
            "node_pools": {"system": {"machine_type": "e2-standard-4", "count": 1, "disk_size": 100},
                           "general": {"machine_type": "e2-standard-8", "count": 1, "disk_size": 150}},
            "maintenance": {"days": ["SA"], "start_utc": "00:00", "hours": 8, "minor_upgrades": True},
            "global_namespaces": ["argocd", "monitoring"]})
        # Its own copy: changing a written file's days never changes the defaults.
        cluster["maintenance"]["days"].append("SU")
        self.assertEqual(create_cluster.MAINTENANCE_DEFAULTS["days"], ["SA"])

    def test_top_level_keys_of_the_example_cluster(self):
        shipped = shipped_cluster()
        self.assertEqual(create_cluster.validate(shipped), [], "the shipped example cluster file")
        cluster = env.cluster_spec(example(), shared_example(), env_args(), {})
        # dns_project is the one key more: optional, and written here.
        self.assertNotIn("dns_project", shipped)
        self.assertEqual(set(cluster), set(shipped) | {"dns_project"})

    def test_on_an_existing_network_in_one_project(self):
        doc = existing_shared()
        del doc["network_project"]
        cluster = env.cluster_spec(example(), doc, env_args(location="europe-west1-b"), {})
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual((cluster["network"]["project"], cluster["network"]["network"]), ("acme-shared", "acme-vpc"))
        self.assertEqual(cluster["location"], "europe-west1-b")

    def test_pools_as_asked(self):
        a = env_args(system_machine_type="n2-standard-4", general_machine_type="n2-standard-8", node_count=3)
        pools = env.cluster_spec(example(), shared_example(), a, {})["node_pools"]
        self.assertEqual(pools["system"], {"machine_type": "n2-standard-4", "count": 3, "disk_size": 100})
        self.assertEqual(pools["general"], {"machine_type": "n2-standard-8", "count": 3, "disk_size": 150})

    def test_the_zones_project(self):
        spec = example()
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "acme-private", "project": "acme-shared"}
        self.assertEqual(env.cluster_spec(spec, shared_example(), env_args(), {})["dns_project"], "acme-shared")

    def test_second_cluster_takes_the_next_block(self):
        first = env.cluster_spec(example(), shared_example(), env_args(), {})
        clusters = {"example-dev-gke1.json": first, "example-gce-dev-gke1.json": shipped_cluster()}
        second = env.cluster_spec(example(), shared_example(), env_args(cluster="example-dev-gke2"), clusters)
        self.assertEqual(create_cluster.validate(second), [])
        self.assertEqual(second["network"]["block"], "10.81.32.0/19")
        self.assertEqual((second["network"]["nodes_cidr"], second["network"]["pods_cidr"]),
                         ("10.81.32.0/23", "10.81.48.0/20"))
        self.assertEqual(create_cluster.block_clashes(second, clusters), [])

    def test_asked_for_block(self):
        cluster = env.cluster_spec(example(), shared_example(), env_args(block="10.81.224.0/19"), {})
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual(cluster["network"]["block"], "10.81.224.0/19")

    def test_bad_inputs_are_caught_by_the_creates_validation(self):
        cluster = env.cluster_spec(example(), shared_example(),
                                   env_args(kubernetes_version="1.36.2", location="europe", node_count=-1), {})
        errors = create_cluster.validate(cluster)
        self.assertAnyIn("kubernetes_version", errors)
        self.assertAnyIn("location:", errors)
        self.assertAnyIn("node_pools.system.count", errors)

    def test_needs_a_range(self):
        spec = example()
        del spec["network"]
        out = self.refused(env.cluster_spec, spec, shared_example(), env_args(), {}, stem="example-dev")
        self.assertIn("environments/example-dev.json has no network.cidr", out)
        self.assertIn("write clusters/example-dev-gke1.json by hand", out)


class LetsEncrypt(Refusing):
    def outputs(self, spec):
        return env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", TF_DNS))

    def test_tfvars(self):
        spec = example()
        doc = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared")
        self.assertEqual(doc, {
            "acme_email": "platform@acme.com", "acme_use_staging": True, "secrets_project": "acme-shared",
            "cost_label_name": "", "cost_label_value": "",
            "hosted_zones": {"dev": {
                "dns_zone_prefix": "dev", "public_dns_zone": "dev.gcp.acme.com",
                "project": "acme-dev", "managed_zone": "dev-gcp-public"}}})

    def test_cost_labels(self):
        spec = example()
        doc = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared",
                                      runtime={"cost_label_name": "team", "cost_label_value": "platform"})
        self.assertEqual((doc["cost_label_name"], doc["cost_label_value"]), ("team", "platform"))

    def test_secret_name_is_what_core_stack_reads(self):
        self.assertEqual(env.cert_secret_name(example()), "gkemanagerzones-dev-dns-zone-certs")

    def test_renew_now(self):
        spec = example()
        doc = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", False, "acme-shared", renew_now=True)
        self.assertFalse(doc["acme_use_staging"])
        self.assertEqual(doc["min_days_remaining"], 365)

    def test_an_existing_public_zone_in_another_project(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "acme-public", "project": "acme-shared"}
        zone = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared")["hosted_zones"]["dev"]
        self.assertEqual((zone["project"], zone["managed_zone"]), ("acme-shared", "acme-public"))

    def test_needs_the_public_zone_recorded(self):
        out = self.refused(env.lets_encrypt_tfvars, example(), {}, "platform@acme.com", True, "acme-shared",
                           stem="example-dev")
        self.assertIn("environments/example-dev.outputs.json records no public zone", out)
        spec = example()
        spec["dns"]["public_zone"] = {"create": False}
        self.assertIn("records no public zone",
                      self.refused(env.lets_encrypt_tfvars, spec, self.outputs(spec), "platform@acme.com", True, "acme-shared"))

    def test_needs_an_email_and_the_secrets_project(self):
        spec = example()
        for email in ("", None, "platform", "platform@acme"):
            self.assertIn("LETS_ENCRYPT_EMAIL",
                          self.refused(env.lets_encrypt_tfvars, spec, self.outputs(spec), email, True, "acme-shared"))
        for project in ("", None, "X"):
            self.assertIn("SECRETS_PROJECT",
                          self.refused(env.lets_encrypt_tfvars, spec, self.outputs(spec), "platform@acme.com", True, project))


# ----------------------------------------------------------- create_cluster
class ClusterMaintenance(unittest.TestCase):
    """When GKE may upgrade a cluster by itself (scripts/create_cluster.py)."""

    def test_the_shipped_example_holds_the_defaults(self):
        self.assertEqual(shipped_cluster()["maintenance"], create_cluster.MAINTENANCE_DEFAULTS)

    def test_a_file_without_it_is_valid_and_gets_the_defaults(self):
        cluster = shipped_cluster()
        del cluster["maintenance"]
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual(create_cluster.maintenance_window(None), {
            "days": ["SA"], "start_utc": "00:00", "hours": 8, "minor_upgrades": True,
            "start_time": "2026-01-10T00:00:00Z", "end_time": "2026-01-10T08:00:00Z",
            "recurrence": "FREQ=WEEKLY;BYDAY=SA"})

    def test_the_default_window_opens_on_a_saturday(self):
        import datetime
        start = create_cluster.maintenance_window(None)["start_time"]
        self.assertEqual(datetime.datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ").strftime("%a"), "Sat")

    def test_one_key_changes_and_the_rest_stay_default(self):
        w = create_cluster.maintenance_window({"minor_upgrades": False})
        self.assertEqual((w["minor_upgrades"], w["days"], w["hours"]), (False, ["SA"], 8))

    def test_days_in_week_order_and_a_window_over_midnight(self):
        w = create_cluster.maintenance_window({"days": ["SU", "WE"], "start_utc": "22:30", "hours": 6})
        self.assertEqual(w["days"], ["WE", "SU"])
        self.assertEqual(w["recurrence"], "FREQ=WEEKLY;BYDAY=WE,SU")
        # The first opening is on the first of its days: a Wednesday.
        self.assertEqual((w["start_time"], w["end_time"]), ("2026-01-07T22:30:00Z", "2026-01-08T04:30:00Z"))

    def test_the_same_file_gives_the_same_window(self):
        m = {"days": ["MO", "FR"], "start_utc": "03:00", "hours": 4}
        self.assertEqual(create_cluster.maintenance_window(m), create_cluster.maintenance_window(dict(m)))

    def test_the_smallest_window_meets_gkes_floor(self):
        # 48 hours of windows in any 92 days: 13 whole weeks of one 4-hour day.
        self.assertGreaterEqual(13 * 4, 48)
        self.assertEqual(create_cluster.validate_maintenance({"days": ["TU"], "hours": 4}), [])

    def test_refused(self):
        for m, word in (("SA", "must be an object"),
                        ({"day": "SA"}, "unknown keys ['day']"),
                        ({"days": []}, "maintenance.days"),
                        ({"days": "SA"}, "maintenance.days"),
                        ({"days": ["sa"]}, "maintenance.days"),
                        ({"days": ["SA", "SA"]}, "maintenance.days"),
                        ({"days": ["Saturday"]}, "maintenance.days"),
                        ({"start_utc": "24:00"}, "maintenance.start_utc"),
                        ({"start_utc": "2:00"}, "maintenance.start_utc"),
                        ({"start_utc": 2}, "maintenance.start_utc"),
                        ({"hours": 3}, "maintenance.hours"),
                        ({"hours": 25}, "maintenance.hours"),
                        ({"hours": 4.5}, "maintenance.hours"),
                        ({"hours": True}, "maintenance.hours"),
                        ({"minor_upgrades": "no"}, "maintenance.minor_upgrades")):
            with self.subTest(m=m):
                errors = create_cluster.validate_maintenance(m)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(word, errors[0])

    def test_a_cluster_file_with_a_bad_one_is_refused(self):
        cluster = shipped_cluster()
        cluster["maintenance"] = {"hours": 2}
        self.assertEqual(len(create_cluster.validate(cluster)), 1)


class ClusterNetwork(Refusing):
    """The two shapes of a cluster file's network (scripts/create_cluster.py)."""

    def test_existing_subnet(self):
        net = shipped_cluster()["network"]
        self.assertNotIn("create", net)
        self.assertEqual(create_cluster.validate_network(net), [])
        net["create"] = False
        net["project"] = "acme-network"
        self.assertEqual(create_cluster.validate_network(net), [])
        for k in ("services_range", "master_cidr"):
            del net[k]
        self.assertEqual(create_cluster.validate_network(net), [])

    def test_unknown_keys(self):
        net = shipped_cluster()["network"]
        net["cidr"] = "10.81.0.0/16"
        self.assertEqual(create_cluster.validate_network(net), ["network: unknown keys ['cidr']"])

    def test_create_must_be_a_boolean(self):
        net = shipped_cluster()["network"]
        net["create"] = "true"
        self.assertEqual(create_cluster.validate_network(net), ["network.create: true or false"])

    def test_names(self):
        for k in ("network", "subnetwork", "pods_range"):
            for value in (None, "", "Not A Name", "a" * 64):
                for net in (shipped_cluster()["network"], created_network()):
                    if value is None:
                        del net[k]
                    else:
                        net[k] = value
                    errors = create_cluster.validate_network(net)
                    self.assertEqual(len(errors), 1, (k, value, errors))
                    self.assertTrue(errors[0].startswith(f"network.{k}:"), (k, value, errors))

    def test_project(self):
        net = shipped_cluster()["network"]
        net["project"] = "X"
        errors = create_cluster.validate_network(net)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("network.project: not a Google Cloud project ID: 'X'"))

    def test_master_cidr(self):
        for net in (shipped_cluster()["network"], created_network()):
            net["master_cidr"] = "172.16.0.16/28"
            self.assertEqual(create_cluster.validate_network(net), [])
            net["master_cidr"] = "172.16.0.0/24"
            self.assertEqual(create_cluster.validate_network(net), ["network.master_cidr must be a /28"])
            net["master_cidr"] = "nonsense"
            errors = create_cluster.validate_network(net)
            self.assertEqual(len(errors), 1)
            self.assertTrue(errors[0].startswith("network.master_cidr: a /28 for the control plane"))

    def test_existing_subnet_services_range(self):
        net = shipped_cluster()["network"]
        net["services_range"] = "Not A Name"
        errors = create_cluster.validate_network(net)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("network.services_range: the subnet's secondary range for services"))

    def test_block_keys_are_refused_on_an_existing_subnet(self):
        for create in (False, None):
            for keys in (("block",), ("nodes_cidr",), ("pods_cidr",), ("services_cidr",),
                         ("block", "nodes_cidr", "pods_cidr", "services_cidr")):
                net = shipped_cluster()["network"]
                if create is not None:
                    net["create"] = create
                for k in keys:
                    net[k] = "10.81.0.0/19"
                errors = create_cluster.validate_network(net)
                self.assertEqual(len(errors), 1, (create, keys, errors))
                self.assertIn(f"network: {list(keys)} are only for a subnet the create makes (create true)", errors[0])

    def test_created_subnet(self):
        self.assertEqual(create_cluster.validate_network(created_network()), [])
        net = created_network()
        del net["project"]
        self.assertEqual(create_cluster.validate_network(net), [])

    def test_created_subnet_takes_no_services_range(self):
        errors = create_cluster.validate_network(created_network(services_range="example-dev-gke1-services"))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("network.services_range: not with create true"))

    def test_created_subnet_needs_its_ranges(self):
        for k in create_cluster.BLOCK_KEYS:
            for value in (None, "nonsense", "10.81.0.1/19"):
                net = created_network()
                if value is None:
                    del net[k]
                else:
                    net[k] = value
                self.assertEqual(create_cluster.validate_network(net),
                                 [f"network.{k}: required with create true: an IPv4 range"], (k, value))
        net = {"create": True, "network": "gom-vpc", "subnetwork": "c", "pods_range": "c-pods"}
        self.assertEqual(len(create_cluster.validate_network(net)), 3)

    def test_ranges_must_be_inside_the_block(self):
        for kw in ({"nodes_cidr": "10.81.32.0/23"}, {"pods_cidr": "10.81.48.0/20"}, {"block": "10.82.0.0/19"}):
            self.assertEqual(create_cluster.validate_network(created_network(**kw)),
                             ["network: nodes_cidr and pods_cidr must be inside block"], kw)

    def test_ranges_must_not_overlap(self):
        self.assertEqual(create_cluster.validate_network(created_network(nodes_cidr="10.81.16.0/23")),
                         ["network: nodes_cidr and pods_cidr overlap"])

    def test_minimum_sizes(self):
        self.assertEqual(create_cluster.validate_network(created_network(nodes_cidr="10.81.0.0/26")), [])
        self.assertEqual(create_cluster.validate_network(created_network(nodes_cidr="10.81.0.0/27")),
                         ["network.nodes_cidr: a /26 or larger"])
        self.assertEqual(create_cluster.validate_network(created_network(pods_cidr="10.81.16.0/21")), [])
        self.assertEqual(create_cluster.validate_network(created_network(pods_cidr="10.81.16.0/22")),
                         ["network.pods_cidr: a /21 or larger (each node takes a /24 of it)"])
        # A block of another size is the file's own business.
        self.assertEqual(create_cluster.validate_network(
            created_network(block="10.81.0.0/18", nodes_cidr="10.81.0.0/22", pods_cidr="10.81.32.0/19")), [])

    def test_ipv4_only(self):
        net = created_network(block="fd00::/48", nodes_cidr="fd00::/64", pods_cidr="fd00:0:0:1::/64")
        self.assertEqual(create_cluster.validate_network(net), ["network: IPv4 ranges only"])

    def test_services_cidr(self):
        inside = "network.services_cidr: inside block, and apart from nodes_cidr and pods_cidr"
        for cidr, expected in (("10.81.4.0/22", []), ("10.81.2.0/24", []), ("10.81.8.0/21", []),
                               ("10.81.2.0/25", ["network.services_cidr: a /24 or larger"]),
                               ("10.81.32.0/22", [inside]), ("10.81.0.0/22", [inside]), ("10.81.16.0/22", [inside]),
                               ("10.81.0.0/19", [inside]), ("fd00::/108", None), ("nonsense", None),
                               ("10.81.4.1/22", None)):
            errors = create_cluster.validate_network(created_network(services_cidr=cidr))
            if expected is None:
                self.assertEqual(len(errors), 1, (cidr, errors))
                self.assertTrue(errors[0].startswith("network.services_cidr: an IPv4 range"), (cidr, errors))
            else:
                self.assertEqual(errors, expected, cidr)

    def test_whole_file(self):
        self.assertEqual(create_cluster.validate(created_cluster()), [])
        self.assertEqual(create_cluster.validate(created_cluster(services_cidr="10.81.4.0/22")), [])
        cluster = created_cluster()
        cluster["network"] = "gom-vpc"
        self.assertEqual(create_cluster.validate(cluster), ["network must be an object"])
        cluster = created_cluster()
        del cluster["network"]
        cluster["extra"] = 1
        self.assertEqual(create_cluster.validate(cluster), ["unknown keys ['extra']", "missing network"])

    def test_dns_project(self):
        cluster = shipped_cluster()
        self.assertEqual(create_cluster.validate(cluster), [])
        cluster["dns_project"] = "acme-dev"
        self.assertEqual(create_cluster.validate(cluster), [])
        cluster["dns_project"] = "Not A Project"
        self.assertTrue(any(e.startswith("dns_project:") for e in create_cluster.validate(cluster)))


class ClusterRanges(unittest.TestCase):
    def test_region_of(self):
        self.assertEqual(create_cluster.region_of("europe-west1"), "europe-west1")
        self.assertEqual(create_cluster.region_of("europe-west1-b"), "europe-west1")
        self.assertEqual(create_cluster.region_of("us-central1-f"), "us-central1")
        self.assertEqual(create_cluster.region_of("northamerica-northeast2"), "northamerica-northeast2")

    def test_cluster_ranges(self):
        self.assertEqual([str(r) for r in create_cluster.cluster_ranges(created_cluster())],
                         ["10.81.0.0/19", "10.81.0.0/23", "10.81.16.0/20"])
        self.assertEqual([str(r) for r in create_cluster.cluster_ranges(created_cluster(services_cidr="10.81.4.0/22"))],
                         ["10.81.0.0/19", "10.81.0.0/23", "10.81.16.0/20", "10.81.4.0/22"])

    def test_a_file_on_an_existing_subnet_holds_none(self):
        self.assertEqual(create_cluster.cluster_ranges(shipped_cluster()), [])
        for doc in ({}, {"network": "x"}, {"network": None}, None, [],
                    {"network": {"block": "nonsense", "nodes_cidr": None}}):
            self.assertEqual(create_cluster.cluster_ranges(doc), [], doc)

    def test_block_clashes(self):
        one = created_cluster("one", "10.81.0.0/19")
        two = created_cluster("two", "10.81.32.0/19")
        same = created_cluster("same", "10.81.0.0/19")
        others = {"two.json": two, "same.json": same, "existing.json": shipped_cluster(), "odd.json": []}
        self.assertEqual(create_cluster.block_clashes(one, others), ["same.json"])
        self.assertEqual(create_cluster.block_clashes(two, {"one.json": one, "existing.json": shipped_cluster()}), [])
        self.assertEqual(create_cluster.block_clashes(shipped_cluster(), {"one.json": one}), [])

    def test_any_overlap_is_a_clash(self):
        one = created_cluster("one", "10.81.0.0/19")
        wide = created_cluster("wide", "10.81.0.0/19")
        wide["network"].update({"block": "10.81.0.0/18", "nodes_cidr": "10.81.32.0/23", "pods_cidr": "10.81.48.0/20"})
        hand = {"name": "hand", "network": {"services_cidr": "10.81.20.0/24"}}
        self.assertEqual(create_cluster.block_clashes(one, {"b.json": wide, "a.json": hand}), ["a.json", "b.json"])

    def test_the_cluster_does_not_clash_with_itself(self):
        one = created_cluster("one", "10.81.0.0/19")
        self.assertEqual(create_cluster.block_clashes(one, {"copy-of-one.json": copy.deepcopy(one)}), [])

    def test_ipv6_ranges_do_not_clash_with_ipv4(self):
        one = created_cluster("one", "10.81.0.0/19")
        six = {"name": "six", "network": {"block": "fd00::/48"}}
        self.assertEqual(create_cluster.block_clashes(one, {"six.json": six}), [])


class Prepare(Refusing):
    """create_cluster.py prepare, end to end in a temporary clusters directory."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        old = os.environ.pop("GITHUB_OUTPUT", None)
        if old is not None:
            self.addCleanup(os.environ.__setitem__, "GITHUB_OUTPUT", old)

    def put(self, cluster, fname=None):
        with open(os.path.join(self.tmp, fname or cluster["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(cluster, f)

    def args(self, name, runtime=None):
        return type("A", (), {"cluster": name, "clusters_dir": self.tmp, "runtime": json.dumps(runtime or {}),
                              "out": os.path.join(self.tmp, "out")})()

    def prepare(self, cluster, runtime=None):
        self.put(cluster)
        with contextlib.redirect_stdout(io.StringIO()):
            create_cluster.cmd_prepare(self.args(cluster["name"], runtime))
        return load(os.path.join(self.tmp, "out", "create.auto.tfvars.json"))

    def test_existing_subnet_defaults(self):
        shipped = shipped_cluster()
        doc = self.prepare(shipped, {"secrets_project": "acme-shared"})
        self.assertEqual(doc["runtime"], {"secrets_project": "acme-shared"})
        self.assertEqual(doc["cluster"]["network"], {
            "network": "client-vpc", "subnetwork": "gke-dev", "pods_range": "gke-dev-pods",
            "services_range": "gke-dev-services", "master_cidr": "172.16.0.0/28",
            "create": False, "project": shipped["project"], "region": "europe-west1",
            "services_cidr": "", "block": "", "nodes_cidr": "", "pods_cidr": ""})
        pools = doc["cluster"]["node_pools"]
        self.assertEqual({name: p["spot"] for name, p in pools.items()}, {"system": False, "general": False, "spot": True})
        self.assertEqual(doc["cluster"]["global_namespaces"], ["argocd", "monitoring"])

    def test_optional_keys_are_filled(self):
        cluster = shipped_cluster()
        cluster["location"] = "europe-west1-b"
        del cluster["global_namespaces"]
        for k in ("services_range", "master_cidr"):
            del cluster["network"][k]
        cluster["network"]["project"] = "acme-network"
        doc = self.prepare(cluster)
        self.assertEqual(doc["cluster"]["global_namespaces"], [])
        net = doc["cluster"]["network"]
        self.assertEqual((net["services_range"], net["master_cidr"]), ("", ""))
        self.assertEqual((net["project"], net["region"]), ("acme-network", "europe-west1"))
        self.assertEqual(doc["cluster"]["location"], "europe-west1-b")

    def test_created_subnet(self):
        doc = self.prepare(created_cluster())
        self.assertEqual(doc["cluster"]["network"], {
            "create": True, "project": "acme-network", "network": "gom-vpc", "subnetwork": "example-dev-gke1",
            "pods_range": "example-dev-gke1-pods", "block": "10.81.0.0/19", "nodes_cidr": "10.81.0.0/23",
            "pods_cidr": "10.81.16.0/20", "region": "europe-west1", "services_range": "", "master_cidr": "",
            "services_cidr": ""})

    def test_created_services_range_is_named_after_the_subnet(self):
        net = self.prepare(created_cluster(services_cidr="10.81.4.0/22"))["cluster"]["network"]
        self.assertEqual((net["services_cidr"], net["services_range"]), ("10.81.4.0/22", "example-dev-gke1-services"))

    def test_the_file_environment_py_writes(self):
        cluster = env.cluster_spec(example(), shared_example(), env_args(), {})
        doc = self.prepare(cluster, {"dns_project": "acme-shared"})
        self.assertEqual(doc["cluster"]["name"], "example-dev-gke1")
        self.assertTrue(doc["cluster"]["network"]["create"])
        # dns_project moves to the runtime: the cluster variable is as it was.
        self.assertEqual(doc["runtime"]["dns_project"], "acme-dev")
        self.assertNotIn("dns_project", doc["cluster"])

    def test_unset_dns_project_is_the_workflows(self):
        doc = self.prepare(shipped_cluster(), {"dns_project": "acme-shared", "secrets_project": "acme-shared"})
        self.assertEqual(doc["runtime"]["dns_project"], "acme-shared")
        self.assertNotIn("dns_project", doc["cluster"])

    def test_set_dns_project_replaces_the_workflows(self):
        cluster = shipped_cluster()
        cluster["dns_project"] = "acme-dev"
        doc = self.prepare(cluster, {"dns_project": "acme-shared", "secrets_project": "acme-shared"})
        self.assertEqual(doc["runtime"]["dns_project"], "acme-dev")
        self.assertEqual(doc["runtime"]["secrets_project"], "acme-shared")
        self.assertNotIn("dns_project", doc["cluster"])

    def test_overlap_is_refused(self):
        self.put(created_cluster("example-dev-gke1", "10.81.0.0/19"))
        self.put(created_cluster("example-dev-gke3", "10.81.64.0/19"))
        self.put(shipped_cluster())
        second = created_cluster("example-dev-gke2", "10.81.0.0/19")
        self.put(second)
        out = self.refused(create_cluster.cmd_prepare, self.args("example-dev-gke2"))
        self.assertIn("clusters/example-dev-gke2.json: its block 10.81.0.0/19 overlaps the ranges of "
                      "clusters/example-dev-gke1.json.", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "out")))
        # On a block of its own it goes through; records are not cluster files.
        self.put(created_cluster("example-dev-gke1", "10.81.0.0/19"), "example-dev-gke1.outputs.json")
        doc = self.prepare(created_cluster("example-dev-gke2", "10.81.32.0/19"))
        self.assertEqual(doc["cluster"]["network"]["block"], "10.81.32.0/19")

    def test_file_must_name_its_cluster(self):
        self.put(created_cluster("example-dev-gke1"), "other.json")
        self.assertIn("clusters/other.json names the cluster 'example-dev-gke1'",
                      self.refused(create_cluster.cmd_prepare, self.args("other")))

    def test_missing_file(self):
        self.assertIn("Cluster file not found", self.refused(create_cluster.cmd_prepare, self.args("nope")))

    def test_every_problem_is_listed(self):
        cluster = created_cluster(services_range="x")
        cluster["kubernetes_version"] = "1.36.2"
        cluster["network"]["pods_cidr"] = "10.81.16.0/22"
        self.put(cluster)
        out = self.refused(create_cluster.cmd_prepare, self.args(cluster["name"]))
        self.assertEqual(out.count("::error::clusters/example-dev-gke1.json: "), 3)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "out")))

    def test_github_outputs(self):
        path = os.path.join(self.tmp, "github_output")
        os.environ["GITHUB_OUTPUT"] = path
        self.addCleanup(os.environ.pop, "GITHUB_OUTPUT", None)
        self.prepare(created_cluster())
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines(), ["project=acme-dev", "location=europe-west1",
                                                     "network_create=true", "network_project=acme-network",
                                             # For the cluster's destroy: where its DNS records are.
                                             "dns_zone=dev.gcp.acme.com", "dns_project="])


# ------------------------------------------------------------- command line
class CommandLine(unittest.TestCase):
    """The commands as the workflows call them, in a copy of the example files."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.envs = os.path.join(self.tmp, "environments")
        self.clusters = os.path.join(self.tmp, "clusters")
        self.shared = os.path.join(self.tmp, "shared-services")
        self.build = os.path.join(self.tmp, "build")
        for d in (self.envs, self.clusters, self.shared):
            os.makedirs(d)
        shutil.copy(EXAMPLE, self.envs)
        shutil.copy(SCHEMA, self.envs)
        shutil.copy(EXAMPLE_CLUSTER, self.clusters)
        shutil.copy(EXAMPLE_SHARED, os.path.join(self.shared, "shared-services.json"))
        self.dirs = ["--environments-dir", self.envs, "--clusters-dir", self.clusters, "--shared-dir", self.shared]
        self.e = ["--environment", "example-dev", *self.dirs]
        old = os.environ.pop("GITHUB_OUTPUT", None)
        if old is not None:
            self.addCleanup(os.environ.__setitem__, "GITHUB_OUTPUT", old)

    def write(self, doc, *parts):
        path = os.path.join(self.tmp, *parts)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return path

    def read(self, *parts):
        return load(os.path.join(self.tmp, *parts))

    def exists(self, *parts):
        return os.path.exists(os.path.join(self.tmp, *parts))

    def github_output(self):
        """Collect what the next commands write for the workflow."""
        path = os.path.join(self.tmp, "github_output")
        os.environ["GITHUB_OUTPUT"] = path
        self.addCleanup(os.environ.pop, "GITHUB_OUTPUT", None)

        def read():
            with open(path, encoding="utf-8") as f:
                return dict(line.rstrip("\n").split("=", 1) for line in f)
        return read

    def no_shared(self):
        os.rename(os.path.join(self.shared, "shared-services.json"), os.path.join(self.shared, "moved.json"))

    def cluster_file(self, name, *more):
        return run(["cluster-file", *self.e, "--cluster", name, "--kubernetes-version", "1.36", *more])

    # ---- shared services
    def test_shared_validate(self):
        outputs = self.github_output()
        code, out = run(["shared-validate", *self.dirs])
        self.assertEqual(code, 0, out)
        self.assertIn("gom: shared services project acme-shared, network project acme-network, region europe-west1", out)
        self.assertIn("network       create, range 10.80.0.0/12", out)
        self.assertIn("subnet        gom-shared-services 10.80.0.0/24", out)
        self.assertEqual(outputs(), {"project": "acme-shared", "network_project": "acme-network",
                                     "region": "europe-west1", "network": "gom-vpc",
                                     "subnetwork": "gom-shared-services", "resolver": "true", "runner": "true",
                                     "lets_encrypt": "true"})

    def test_shared_validate_on_an_existing_network(self):
        doc = existing_shared()
        doc["runner"] = {"create": False}
        self.write(doc, "shared-services", "shared-services.json")
        code, out = run(["shared-validate", *self.dirs])
        self.assertEqual(code, 0, out)
        self.assertIn("network       existing acme-vpc", out)
        self.assertIn("subnet        acme-shared-services\n", out)
        self.assertIn("runner        none", out)

    def test_shared_validate_lists_every_problem(self):
        doc = shared_example()
        doc["name"] = "Gom"
        doc["nat"] = {}
        self.write(doc, "shared-services", "shared-services.json")
        code, out = run(["shared-validate", *self.dirs])
        self.assertEqual(code, 1)
        self.assertEqual(out.count("::error::"), 2)
        self.assertIn("shared-services.json: name:", out)
        self.assertIn("shared-services.json: nat:", out)

    def test_shared_validate_checks_every_environment(self):
        outputs = self.github_output()
        prod = example()
        prod.update({"name": "prod", "region": "europe-west4"})
        prod["network"]["cidr"] = "10.81.128.0/17"
        self.write(prod, "environments", "example-prod.json")
        code, out = run(["shared-validate", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("example-prod.json: region: europe-west4 is not the shared services region", out)
        self.assertIn("example-prod.json: network.cidr 10.81.128.0/17 overlaps 10.81.0.0/16 in environments/example-dev.json", out)
        self.assertIn("example-dev.json: network.cidr 10.81.0.0/16 overlaps 10.81.128.0/17 in environments/example-prod.json", out)
        self.assertEqual(out.count("::error::"), 3)
        self.assertFalse(self.exists("github_output"))
        del outputs
        # Records and the schema in the same directory are not environment files.
        os.remove(os.path.join(self.envs, "example-prod.json"))
        self.write({"dns": {}}, "environments", "example-dev.outputs.json")
        self.assertEqual(run(["shared-validate", *self.dirs])[0], 0)

    def test_shared_commands_need_the_file(self):
        self.no_shared()
        for argv in (["shared-validate"], ["shared-tfvars", "--out", self.build], ["shared-guard"],
                     ["shared-record", "--destroyed"]):
            code, out = run([*argv, *self.dirs])
            self.assertEqual(code, 1, argv)
            self.assertIn("shared-services.json: the one network, its NAT, the resolver and the runner are described "
                          "there", out)
        self.assertFalse(self.exists("build"))

    def test_shared_file_must_be_json(self):
        with open(os.path.join(self.shared, "shared-services.json"), "w", encoding="utf-8") as f:
            f.write("{")
        code, out = run(["shared-validate", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("Shared services file is not valid JSON", out)

    def test_shared_tfvars(self):
        outputs = self.github_output()
        code, out = run(["shared-tfvars", *self.dirs, "--out", self.build, "--runtime", json.dumps(FULL_RUNTIME)])
        self.assertEqual(code, 0, out)
        doc = self.read("build", "shared-services.auto.tfvars.json")
        self.assertEqual(doc, env.shared_tfvars(shared_example(), FULL_RUNTIME))
        self.assertEqual(doc["shared"]["network"]["network"], "gom-vpc")
        self.assertEqual(doc["runtime"]["runner_image"], RUNTIME["runner_image"])
        self.assertEqual(outputs(), {"project": "acme-shared", "network_project": "acme-network",
                                     "region": "europe-west1", "network": "gom-vpc",
                                     "tfvars": os.path.join(self.build, "shared-services.auto.tfvars.json")})

    def test_shared_tfvars_needs_the_runners_values(self):
        code, out = run(["shared-tfvars", *self.dirs, "--out", self.build])
        self.assertEqual(code, 1)
        self.assertIn("runner.create is true but there is no runner_image", out)
        self.assertFalse(self.exists("build"))
        doc = shared_example()
        doc["runner"] = {"create": False}
        doc["lets_encrypt"] = {"create": False}
        self.write(doc, "shared-services", "shared-services.json")
        self.assertEqual(run(["shared-tfvars", *self.dirs, "--out", self.build])[0], 0)
        self.assertFalse(self.read("build", "shared-services.auto.tfvars.json")["shared"]["runner"]["create"])

    def test_shared_guard(self):
        # The shipped example cluster is on a network of its own.
        code, out = run(["shared-guard", *self.dirs])
        self.assertEqual((code, out), (0, "Nothing in the repo depends on the shared services network.\n"))

        self.assertEqual(self.cluster_file("example-dev-gke1")[0], 0)
        tf = self.write(TF_DNS, "dns.outputs.json")
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--terraform-outputs", tf])[0], 0)

        code, out = run(["shared-guard", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("::error::clusters/example-dev-gke1.json is on network gom-vpc", out)
        self.assertIn("::error::environments/example-dev.outputs.json still records the private zone dev-gcp-private", out)
        self.assertIn("Refused: 2 thing(s) still depend on the shared services network", out)

        code, out = run(["shared-guard", *self.dirs, "--force"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("::warning::"), 2)
        self.assertNotIn("::error::", out)
        self.assertIn("force is set: destroying shared services anyway.", out)

        os.remove(os.path.join(self.clusters, "example-dev-gke1.json"))
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--destroyed"])[0], 0)
        self.assertEqual(run(["shared-guard", *self.dirs])[0], 0)

    def test_shared_record(self):
        tf = self.write(TF_SHARED, "shared.outputs.json")
        addresses = self.write([{"name": "b", "address": "10.81.0.2", "purpose": "DNS_RESOLVER"},
                                {"name": "a", "address": "10.80.0.2", "purpose": "DNS_RESOLVER"},
                                {"name": "none"}, "odd"], "addresses.json")
        code, out = run(["shared-record", *self.dirs, "--terraform-outputs", tf, "--resolver-addresses", addresses])
        self.assertEqual(code, 0, out)
        rec = self.read("shared-services", "shared-services.outputs.json")
        self.assertEqual(rec, env.shared_record(shared_example(), TF_SHARED, ["10.80.0.2", "10.81.0.2"]))
        self.assertEqual(rec["resolver"]["addresses"], ["10.80.0.2", "10.81.0.2"])
        self.assertEqual(rec["network"]["network"], "gom-vpc")
        self.assertEqual(rec["runner"]["worker_pool"], "gom-runner")
        # The record does not get in the way of the file.
        self.assertEqual(run(["shared-validate", *self.dirs])[0], 0)

        # Without the addresses: none recorded.
        self.assertEqual(run(["shared-record", *self.dirs, "--terraform-outputs", tf])[0], 0)
        self.assertEqual(self.read("shared-services", "shared-services.outputs.json")["resolver"]["addresses"], [])

        code, out = run(["shared-record", *self.dirs, "--destroyed"])
        self.assertEqual(code, 0)
        self.assertFalse(self.exists("shared-services", "shared-services.outputs.json"))
        self.assertTrue(self.exists("shared-services", "shared-services.json"))
        # Again, with nothing to remove.
        self.assertEqual(run(["shared-record", *self.dirs, "--destroyed"])[0], 0)

    def test_shared_record_needs_one_of_the_two(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run(["shared-record", *self.dirs])[0], 2)
            tf = self.write(TF_SHARED, "shared.outputs.json")
            self.assertEqual(run(["shared-record", *self.dirs, "--terraform-outputs", tf, "--destroyed"])[0], 2)
        code, out = run(["shared-record", *self.dirs, "--terraform-outputs", os.path.join(self.tmp, "nope.json")])
        self.assertEqual(code, 1)
        self.assertIn("Terraform outputs not found", out)

    # ---- an environment
    def test_validate(self):
        outputs = self.github_output()
        code, out = run(["validate", *self.e])
        self.assertEqual(code, 0, out)
        self.assertIn("dev: project acme-dev, region europe-west1, zone dev.gcp.acme.com", out)
        self.assertIn("range         10.81.0.0/16", out)
        self.assertIn("public zone   create", out)
        self.assertEqual(outputs(), {"project": "acme-dev", "region": "europe-west1", "dns_name": "dev.gcp.acme.com"})

    def test_validate_without_a_range_or_zones(self):
        spec = example()
        del spec["network"]
        spec["dns"] = {"public_zone": {"create": False, "managed_zone": "acme-public"},
                       "private_zone": {"create": False}}
        self.write(spec, "environments", "example-dev.json")
        code, out = run(["validate", *self.e])
        self.assertEqual(code, 0, out)
        self.assertIn("range         none", out)
        self.assertIn("public zone   existing acme-public", out)
        self.assertIn("private zone  none", out)

    def test_validate_without_the_shared_services_file(self):
        self.no_shared()
        self.assertEqual(run(["validate", *self.e])[0], 0)

    def test_validate_against_the_shared_services_file(self):
        doc = shared_example()
        doc["region"] = "europe-west4"
        doc["network"].update({"range": "10.96.0.0/12", "cidr": "10.96.0.0/24"})
        self.write(doc, "shared-services", "shared-services.json")
        code, out = run(["validate", *self.e])
        self.assertEqual(code, 1)
        self.assertIn("example-dev.json: region: europe-west1 is not the shared services region europe-west4", out)
        self.assertIn("example-dev.json: network.cidr 10.81.0.0/16 is not inside the network's range 10.96.0.0/12", out)

    def test_validate_with_a_bad_shared_services_file(self):
        doc = shared_example()
        del doc["network"]["range"]
        self.write(doc, "shared-services", "shared-services.json")
        code, out = run(["validate", *self.e])
        self.assertEqual(code, 1)
        self.assertIn("shared-services.json: network.range: required with create true", out)

    def test_validate_against_the_other_environments(self):
        shutil.copy(EXAMPLE, os.path.join(self.envs, "other.json"))
        code, out = run(["validate", *self.e])
        self.assertEqual(code, 1)
        self.assertIn("example-dev.json: network.cidr 10.81.0.0/16 overlaps 10.81.0.0/16 in environments/other.json", out)
        # A file that is not JSON is not an environment file.
        with open(os.path.join(self.envs, "other.json"), "w", encoding="utf-8") as f:
            f.write("{")
        self.assertEqual(run(["validate", *self.e])[0], 0)

    def test_file_name_and_name_need_not_match(self):
        os.rename(os.path.join(self.envs, "example-dev.json"), os.path.join(self.envs, "other.json"))
        code, out = run(["validate", "--environment", "other", *self.dirs])
        self.assertEqual(code, 0, out)
        self.assertIn("dev.gcp.acme.com", out)

    def test_bad_file_name(self):
        for stem in ("../x", "Example", "a.b", ""):
            code, out = run(["validate", "--environment", stem, *self.dirs])
            self.assertEqual(code, 1, stem)
            self.assertIn("Not an environment file name", out)

    def test_missing_file(self):
        code, out = run(["validate", "--environment", "nope", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("Environment file not found", out)

    def test_every_problem_is_listed_before_anything_runs(self):
        spec = example()
        spec["nat"] = {"create": True}
        del spec["dns"]
        self.write(spec, "environments", "example-dev.json")
        code, out = run(["tfvars", *self.e, "--unit", "dns", "--out", self.build])
        self.assertEqual(code, 1)
        self.assertIn("example-dev.json: unknown keys ['nat'] (nat is the shared services file's now", out)
        self.assertIn("example-dev.json: missing dns", out)
        self.assertFalse(self.exists("build"))

    def test_tfvars(self):
        outputs = self.github_output()
        runtime = {"cost_label_name": "team", "cost_label_value": "platform"}
        code, out = run(["tfvars", *self.e, "--unit", "dns", "--out", self.build, "--runtime", json.dumps(runtime)])
        self.assertEqual(code, 0, out)
        doc = self.read("build", "dns.auto.tfvars.json")
        self.assertEqual(doc, env.unit_tfvars(example(), "dns", shared_example(), runtime))
        self.assertEqual((doc["environment"]["network"], doc["environment"]["network_project"]), ("gom-vpc", "acme-network"))
        self.assertEqual(outputs(), {
            "project": "acme-dev", "region": "europe-west1", "dns_name": "dev.gcp.acme.com",
            "tfvars": os.path.join(self.build, "dns.auto.tfvars.json"),
            "public_zone": "dev-gcp-public", "public_zone_project": "acme-dev", "public_zone_created": "true",
            "private_zone": "dev-gcp-private", "private_zone_created": "true"})
        # A destroy reads the same variables.
        os.remove(os.path.join(self.build, "dns.auto.tfvars.json"))
        self.assertEqual(run(["tfvars", *self.e, "--unit", "dns", "--out", self.build, "--destroy",
                              "--runtime", json.dumps(runtime)])[0], 0)
        self.assertEqual(self.read("build", "dns.auto.tfvars.json"), doc)

    def test_tfvars_private_zone_needs_the_shared_services_file(self):
        self.no_shared()
        code, out = run(["tfvars", *self.e, "--unit", "dns", "--out", self.build])
        self.assertEqual(code, 1)
        # The message names the file, not the name inside it.
        self.assertIn("dns.private_zone.create is true in environments/example-dev.json", out)
        self.assertFalse(self.exists("build"))
        spec = example()
        spec["dns"]["private_zone"] = {"create": False}
        self.write(spec, "environments", "example-dev.json")
        self.assertEqual(run(["tfvars", *self.e, "--unit", "dns", "--out", self.build])[0], 0)
        self.assertEqual(self.read("build", "dns.auto.tfvars.json")["environment"]["network"], "")

    def test_there_is_no_network_unit(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run(["tfvars", *self.e, "--unit", "network", "--out", self.build])[0], 2)
        self.assertIn("invalid choice: 'network'", err.getvalue())

    def test_guard_and_records(self):
        self.assertEqual(run(["guard", *self.e, "--unit", "dns"]),
                         (0, "Nothing in the repo depends on dev's dns.\n"))
        self.assertEqual(self.cluster_file("example-dev-gke1")[0], 0)
        sets = self.write([{"name": "dev.gcp.acme.com.", "type": "NS"},
                           {"name": "dev.gcp.acme.com.", "type": "SOA"},
                           {"name": "argocd.dev.gcp.acme.com.", "type": "A"}], "records.json")
        private = self.write([{"name": "dev.gcp.acme.com.", "type": "NS"},
                              {"name": "db.dev.gcp.acme.com.", "type": "CNAME"}], "private.json")
        # Refused for the cluster file and the records left in the zones.
        code, out = run(["guard", *self.e, "--unit", "dns", "--record-sets", sets, "--record-sets", private])
        self.assertEqual(code, 1)
        self.assertIn("::error::clusters/example-dev-gke1.json uses the zone dev.gcp.acme.com", out)
        self.assertIn("::error::the zone still has the record argocd.dev.gcp.acme.com. A", out)
        self.assertIn("::error::the zone still has the record db.dev.gcp.acme.com. CNAME", out)
        self.assertIn("Refused: 3 thing(s) still depend on dev's dns", out)
        # force goes on, and says what it is overriding
        code, out = run(["guard", *self.e, "--unit", "dns", "--record-sets", sets, "--force"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("::warning::"), 2)
        self.assertIn("force is set: destroying dev's dns anyway.", out)
        self.assertEqual(run(["records", *self.e, "--record-sets", sets]), (0, "argocd.dev.gcp.acme.com.\tA\n"))
        # with the cluster gone and the zone empty
        os.remove(os.path.join(self.clusters, "example-dev-gke1.json"))
        empty = self.write([{"name": "dev.gcp.acme.com.", "type": "NS"}], "empty.json")
        self.assertEqual(run(["guard", *self.e, "--unit", "dns", "--record-sets", empty])[0], 0)
        self.assertEqual(run(["records", *self.e, "--record-sets", empty]), (0, ""))

    def test_record(self):
        tf = self.write(TF_DNS, "dns.outputs.json")
        code, out = run(["record", *self.e, "--unit", "dns", "--terraform-outputs", tf])
        self.assertEqual(code, 0, out)
        record = self.read("environments", "example-dev.outputs.json")
        self.assertEqual(sorted(record), ["cloud", "dns", "name", "project", "region"])
        self.assertEqual(record["dns"], env.unit_record(example(), "dns", TF_DNS))
        self.assertEqual(len(record["dns"]["public_zone"]["name_servers"]), 2)
        # The record in the directory is not taken for an environment file.
        self.assertEqual(run(["validate", *self.e])[0], 0)
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--destroyed"])[0], 0)
        self.assertFalse(self.exists("environments", "example-dev.outputs.json"))
        self.assertTrue(self.exists("environments", "example-dev.json"))
        # Again, with nothing to remove.
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--destroyed"])[0], 0)

    def test_record_drops_an_old_network_section(self):
        self.write({"cloud": "gcp", "name": "dev", "project": "acme-dev", "region": "europe-west1",
                    "network": {"created": True, "network": "dev-vpc", "subnetwork": "dev-gke"}},
                   "environments", "example-dev.outputs.json")
        tf = self.write(TF_DNS, "dns.outputs.json")
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--terraform-outputs", tf])[0], 0)
        self.assertEqual(sorted(self.read("environments", "example-dev.outputs.json")),
                         ["cloud", "dns", "name", "project", "region"])
        # With the dns section gone too nothing is left to record.
        self.write({"cloud": "gcp", "network": {"created": True}}, "environments", "example-dev.outputs.json")
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--destroyed"])[0], 0)
        self.assertFalse(self.exists("environments", "example-dev.outputs.json"))

    # ---- cluster files
    def test_cluster_file(self):
        outputs = self.github_output()
        code, out = self.cluster_file("example-dev-gke1")
        self.assertEqual(code, 0, out)
        self.assertIn("block 10.81.0.0/19 of dev's range (nodes 10.81.0.0/23, pods 10.81.16.0/20), Kubernetes 1.36", out)
        self.assertEqual(outputs(), {"block": "10.81.0.0/19", "nodes_cidr": "10.81.0.0/23", "pods_cidr": "10.81.16.0/20"})
        first = self.read("clusters", "example-dev-gke1.json")
        self.assertEqual(create_cluster.validate(first), [])
        self.assertEqual(first, env.cluster_spec(example(), shared_example(), env_args(), {}))

        # Never overwritten.
        code, out = self.cluster_file("example-dev-gke1")
        self.assertEqual(code, 1)
        self.assertIn("never overwritten", out)
        self.assertEqual(self.read("clusters", "example-dev-gke1.json"), first)

        # A second cluster takes the next block.
        code, out = self.cluster_file("example-dev-gke2", "--location", "europe-west1-b", "--node-count", "2")
        self.assertEqual(code, 0, out)
        second = self.read("clusters", "example-dev-gke2.json")
        self.assertEqual(create_cluster.validate(second), [])
        self.assertEqual(second["network"]["block"], "10.81.32.0/19")
        self.assertNotEqual(first["network"]["block"], second["network"]["block"])
        self.assertEqual((second["location"], second["node_pools"]["general"]["count"]), ("europe-west1-b", 2))
        self.assertEqual(create_cluster.block_clashes(second, env.cluster_files(self.clusters)), [])

        # The create's own prepare accepts both.
        for name in ("example-dev-gke1", "example-dev-gke2"):
            with contextlib.redirect_stdout(io.StringIO()):
                a = type("A", (), {"cluster": name, "clusters_dir": self.clusters, "runtime": "{}",
                                   "out": os.path.join(self.tmp, "create", name)})()
                create_cluster.cmd_prepare(a)
            self.assertEqual(self.read("create", name, "create.auto.tfvars.json")["cluster"]["name"], name)

        # With the first gone its block is free again.
        os.remove(os.path.join(self.clusters, "example-dev-gke1.json"))
        self.assertEqual(self.cluster_file("example-dev-gke3")[0], 0)
        self.assertEqual(self.read("clusters", "example-dev-gke3.json")["network"]["block"], "10.81.0.0/19")

    def test_cluster_file_on_an_asked_for_block(self):
        self.assertEqual(self.cluster_file("example-dev-gke1", "--block", "10.81.64.0/19")[0], 0)
        self.assertEqual(self.read("clusters", "example-dev-gke1.json")["network"]["block"], "10.81.64.0/19")
        code, out = self.cluster_file("example-dev-gke2", "--block", "10.81.64.0/19")
        self.assertEqual(code, 1)
        self.assertIn("block 10.81.64.0/19 is taken: it overlaps the ranges of clusters/example-dev-gke1.json", out)
        code, out = self.cluster_file("example-dev-gke2", "--block", "10.82.0.0/19")
        self.assertEqual(code, 1)
        self.assertIn("is not a /19 inside the environment's range 10.81.0.0/16", out)
        self.assertFalse(self.exists("clusters", "example-dev-gke2.json"))

    def test_cluster_file_when_the_range_is_full(self):
        spec = example()
        spec["network"]["cidr"] = "10.81.0.0/19"
        self.write(spec, "environments", "example-dev.json")
        self.assertEqual(self.cluster_file("example-dev-gke1")[0], 0)
        code, out = self.cluster_file("example-dev-gke2")
        self.assertEqual(code, 1)
        self.assertIn("has no free /19 left", out)
        self.assertFalse(self.exists("clusters", "example-dev-gke2.json"))

    def test_cluster_file_needs_a_range(self):
        spec = example()
        del spec["network"]
        self.write(spec, "environments", "example-dev.json")
        code, out = self.cluster_file("example-dev-gke1")
        self.assertEqual(code, 1)
        self.assertIn("environments/example-dev.json has no network.cidr", out)

    def test_cluster_file_needs_the_shared_services_file(self):
        self.no_shared()
        code, out = self.cluster_file("example-dev-gke1")
        self.assertEqual(code, 1)
        self.assertIn("shared-services.json: the one network", out)
        self.assertFalse(self.exists("clusters", "example-dev-gke1.json"))

    def test_cluster_file_is_checked_before_it_is_written(self):
        code, out = run(["cluster-file", *self.e, "--cluster", "Example", "--kubernetes-version", "1.36.2"])
        self.assertEqual(code, 1)
        self.assertIn("Example.json: name:", out)
        self.assertIn("Example.json: kubernetes_version:", out)
        self.assertFalse(self.exists("clusters", "Example.json"))

    # ---- Let's Encrypt
    def test_lets_encrypt_tfvars(self):
        le = ["lets-encrypt-tfvars", *self.e, "--email", "platform@acme.com", "--secrets-project", "acme-shared",
              "--out", self.build]
        code, out = run([*le, "--staging", "true"])
        self.assertEqual(code, 1)
        self.assertIn("environments/example-dev.outputs.json records no public zone", out)

        tf = self.write(TF_DNS, "dns.outputs.json")
        self.assertEqual(run(["record", *self.e, "--unit", "dns", "--terraform-outputs", tf])[0], 0)
        outputs = self.github_output()
        code, out = run([*le, "--staging", "true", "--runtime", '{"cost_label_name": "team"}'])
        self.assertEqual(code, 0, out)
        self.assertIn("*.dev.gcp.acme.com -> gkemanagerzones-dev-dns-zone-certs in acme-shared (STAGING: an untrusted root)", out)
        doc = self.read("build", "lets-encrypt.auto.tfvars.json")
        self.assertTrue(doc["acme_use_staging"])
        self.assertEqual(doc["cost_label_name"], "team")
        self.assertEqual(doc["hosted_zones"]["dev"]["managed_zone"], "dev-gcp-public")
        self.assertNotIn("min_days_remaining", doc)
        self.assertEqual(outputs(), {
            "tfvars": os.path.join(self.build, "lets-encrypt.auto.tfvars.json"), "secret": "gkemanagerzones-dev-dns-zone-certs",
            "dns_name": "dev.gcp.acme.com", "zone_project": "acme-dev", "managed_zone": "dev-gcp-public"})

        code, out = run([*le, "--staging", "false", "--renew-now"])
        self.assertEqual(code, 0, out)
        self.assertNotIn("STAGING", out)
        doc = self.read("build", "lets-encrypt.auto.tfvars.json")
        self.assertFalse(doc["acme_use_staging"])
        self.assertEqual(doc["min_days_remaining"], 365)


if __name__ == "__main__":
    unittest.main()
