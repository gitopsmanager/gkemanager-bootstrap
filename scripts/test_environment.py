#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Tests for scripts/environment.py, against the example files
(environments/example-dev.json, clusters/example-gce-dev-gke1.json).

    python3 scripts/test_environment.py        (or: python3 -m unittest discover scripts)

Standard library only. Nothing here reaches Google Cloud or GitHub.
"""
import contextlib
import copy
import io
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

EXAMPLE = os.path.join(ROOT, "environments", "example-dev.json")
SCHEMA = os.path.join(ROOT, "environments", "environment.schema.json")
EXAMPLE_CLUSTER = os.path.join(ROOT, "clusters", "example-gce-dev-gke1.json")


def example():
    with open(EXAMPLE, encoding="utf-8") as f:
        return json.load(f)


def existing_network():
    return {"create": False, "network": "client-vpc", "subnetwork": "gke-dev",
            "pods_range": "gke-dev-pods", "services_range": "gke-dev-services"}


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


class Validate(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(env.validate(example()), [])

    def test_example_name_is_not_its_file_name(self):
        # The workflows' environment input is the file's stem; name inside
        # names the resources and the zone.
        self.assertEqual(example()["name"], "dev")
        self.assertEqual(os.path.basename(EXAMPLE), "example-dev.json")

    def test_zone_name(self):
        self.assertEqual(env.dns_name(example()), "dev.gcp.acme.com")

    def test_missing_and_unknown_keys(self):
        spec = example()
        del spec["nat"]
        spec["extra"] = 1
        errors = env.validate(spec)
        self.assertIn("missing nat", errors)
        self.assertTrue(any("unknown keys" in e for e in errors))

    def test_bad_names(self):
        for key, value in (("name", "Dev"), ("name", "a" * 21), ("domain", "acme"), ("project", "x"),
                           ("region", "europe-west1-b")):
            spec = example()
            spec[key] = value
            self.assertTrue(any(e.startswith(key + ":") for e in env.validate(spec)), (key, value))

    def test_cidr(self):
        for cidr, ok in (("10.20.0.0/16", True), ("10.0.0.0/8", True), ("192.168.0.0/20", True),
                         ("10.20.0.0/24", False), ("8.8.0.0/16", False), ("nonsense", False), (None, False)):
            spec = example()
            if cidr is None:
                del spec["network"]["cidr"]
            else:
                spec["network"]["cidr"] = cidr
            self.assertEqual(env.validate(spec) == [], ok, cidr)

    def test_created_network_takes_no_names(self):
        spec = example()
        spec["network"]["network"] = "client-vpc"
        self.assertTrue(any("unknown keys" in e for e in env.validate(spec)))

    def test_existing_network(self):
        spec = example()
        spec["network"] = existing_network()
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.network_names(spec)["subnetwork"], "gke-dev")

    def test_existing_network_all_names_or_none(self):
        spec = example()
        spec["network"] = existing_network()
        del spec["network"]["pods_range"]
        self.assertTrue(any("all four" in e for e in env.validate(spec)))

    def test_nat_needs_a_network(self):
        spec = example()
        spec["network"] = {"create": False}
        spec["dns"]["private_zone"] = {"create": False}
        errors = env.validate(spec)
        self.assertEqual(len(errors), 1)
        self.assertIn("nat.create is true but there is no network", errors[0])

    def test_nat_on_an_existing_network(self):
        spec = example()
        spec["network"] = existing_network()
        self.assertEqual(env.validate(spec), [])

    def test_private_zone_needs_a_network(self):
        spec = example()
        spec["network"] = {"create": False}
        spec["nat"] = {"create": False}
        errors = env.validate(spec)
        self.assertEqual(len(errors), 1)
        self.assertIn("dns.private_zone.create is true but there is no network", errors[0])

    def test_everything_off(self):
        spec = example()
        spec["network"] = {"create": False}
        spec["nat"] = {"create": False}
        spec["dns"] = {"public_zone": {"create": False}, "private_zone": {"create": False}}
        self.assertEqual(env.validate(spec), [])
        self.assertIsNone(env.network_names(spec))
        self.assertEqual(env.zone_names(spec), {"public": None, "private": None})

    def test_existing_zone(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "client-public", "project": "client-dns"}
        self.assertEqual(env.validate(spec), [])
        self.assertEqual(env.zone_names(spec)["public"], {"managed_zone": "client-public", "project": "client-dns"})

    def test_created_zone_takes_no_name(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": True, "managed_zone": "client-public"}
        self.assertTrue(any("dns.public_zone: unknown keys" in e for e in env.validate(spec)))

    def test_switches_must_be_booleans(self):
        for path in (("network",), ("nat",), ("dns", "public_zone"), ("dns", "private_zone")):
            spec = example()
            node = spec
            for k in path:
                node = node[k]
            node["create"] = "yes"
            self.assertTrue(any("create true or false" in e for e in env.validate(spec)), path)


class Schema(unittest.TestCase):
    """The schema is for editors; the script is the check. They must agree on
    the keys."""

    def setUp(self):
        with open(SCHEMA, encoding="utf-8") as f:
            self.schema = json.load(f)

    def test_top_level_keys(self):
        self.assertEqual(set(self.schema["properties"]), env.SPEC_KEYS)
        self.assertEqual(set(self.schema["required"]), env.SPEC_KEYS)
        self.assertEqual(set(example()), env.SPEC_KEYS)

    def test_network_keys(self):
        created, existing = self.schema["properties"]["network"]["oneOf"]
        self.assertEqual(set(created["properties"]), env.NETWORK_CREATE_KEYS)
        self.assertEqual(set(existing["properties"]), env.NETWORK_EXISTING_KEYS)

    def test_zone_keys(self):
        created, existing = self.schema["$defs"]["zone"]["oneOf"]
        self.assertEqual(set(created["properties"]), env.ZONE_CREATE_KEYS)
        self.assertEqual(set(existing["properties"]), env.ZONE_EXISTING_KEYS)
        self.assertEqual(set(self.schema["properties"]["dns"]["properties"]), env.DNS_KEYS)

    def test_name_pattern(self):
        self.assertEqual(self.schema["properties"]["name"]["pattern"], env.NAME_RE.pattern)


class Tfvars(unittest.TestCase):
    def test_network_unit(self):
        doc = env.unit_tfvars(example(), "network", {}, {})
        self.assertEqual(doc["environment"]["network"], {
            "create": True, "cidr": "10.20.0.0/16", "network": "dev-vpc", "subnetwork": "dev-gke",
            "pods_range": "dev-gke-pods", "services_range": "dev-gke-services"})
        self.assertEqual(doc["environment"]["nat"], {"create": True})
        self.assertEqual(doc["runtime"], {"cost_label_name": "", "cost_label_value": ""})

    def test_network_unit_with_nothing_named(self):
        spec = example()
        spec["network"] = {"create": False}
        spec["nat"] = {"create": False}
        spec["dns"]["private_zone"] = {"create": False}
        net = env.unit_tfvars(spec, "network", {}, {})["environment"]["network"]
        self.assertEqual(net, {"create": False, "cidr": "", "network": "", "subnetwork": "",
                               "pods_range": "", "services_range": ""})

    def test_dns_unit_needs_the_network_recorded(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            env.unit_tfvars(example(), "dns", {}, {})
        self.assertIn("run environment-network", out.getvalue())

    def test_dns_unit(self):
        spec = example()
        outputs = env.merge_record(spec, {}, "network", env.unit_record(spec, "network", {}))
        doc = env.unit_tfvars(spec, "dns", outputs, {"cost_label_name": "team", "cost_label_value": "platform"})
        self.assertEqual(doc["environment"], {
            "name": "dev", "project": "acme-dev", "dns_name": "dev.gcp.acme.com",
            "public_zone": {"create": True, "managed_zone": "dev-gcp-public"},
            "private_zone": {"create": True, "managed_zone": "dev-gcp-private"},
            "network": "dev-vpc"})
        self.assertEqual(doc["runtime"]["cost_label_name"], "team")

    def test_dns_unit_on_an_existing_network_needs_no_record(self):
        spec = example()
        spec["network"] = existing_network()
        self.assertEqual(env.unit_tfvars(spec, "dns", {}, {})["environment"]["network"], "client-vpc")

    def test_dns_destroy_needs_no_record(self):
        self.assertEqual(env.unit_tfvars(example(), "dns", {}, {}, destroy=True)["environment"]["network"],
                         "dev-vpc")

    def test_no_private_zone_no_network(self):
        spec = example()
        spec["dns"]["private_zone"] = {"create": False}
        self.assertEqual(env.unit_tfvars(spec, "dns", {}, {})["environment"]["network"], "")


class Record(unittest.TestCase):
    TF_NETWORK = {"nodes_cidr": {"value": "10.20.0.0/20"}, "pods_cidr": {"value": "10.20.128.0/17"},
                  "services_cidr": {"value": "10.20.16.0/20"}, "nat_router": {"value": "dev-nat-router"}}
    TF_DNS = {"public_name_servers": {"value": ["ns-cloud-a1.googledomains.com.", "ns-cloud-a2.googledomains.com."]}}

    def test_network_section(self):
        rec = env.unit_record(example(), "network", self.TF_NETWORK)
        self.assertEqual(rec["network"], "dev-vpc")
        self.assertEqual(rec["pods_cidr"], "10.20.128.0/17")
        self.assertEqual(rec["nat_router"], "dev-nat-router")
        self.assertTrue(rec["created"])

    def test_existing_network_is_recorded_as_named(self):
        spec = example()
        spec["network"] = existing_network()
        spec["nat"] = {"create": False}
        self.assertEqual(env.unit_record(spec, "network", {}), {
            "created": False, "network": "client-vpc", "subnetwork": "gke-dev", "pods_range": "gke-dev-pods",
            "services_range": "gke-dev-services", "nat": False})

    def test_dns_section(self):
        rec = env.unit_record(example(), "dns", self.TF_DNS)
        self.assertEqual(rec["dns_zone"], "dev.gcp.acme.com")
        self.assertEqual(rec["public_zone"]["managed_zone"], "dev-gcp-public")
        self.assertEqual(len(rec["public_zone"]["name_servers"]), 2)
        self.assertEqual(rec["private_zone"], {"created": True, "managed_zone": "dev-gcp-private",
                                               "project": "acme-dev"})

    def test_sections_are_merged_and_taken_out(self):
        spec = example()
        doc = env.merge_record(spec, {}, "network", env.unit_record(spec, "network", self.TF_NETWORK))
        doc = env.merge_record(spec, doc, "dns", env.unit_record(spec, "dns", self.TF_DNS))
        self.assertEqual(doc["cloud"], "gcp")
        self.assertEqual(doc["project"], "acme-dev")
        self.assertIn("network", doc)
        self.assertIn("dns", doc)
        doc = env.merge_record(spec, doc, "dns", None)
        self.assertNotIn("dns", doc)
        self.assertIn("network", doc)


class Guard(unittest.TestCase):
    def cluster(self):
        """A cluster file as environment-cluster-file.yml would write it."""
        spec = example()
        outputs = env.merge_record(spec, {}, "network", env.unit_record(spec, "network", {}))
        a = env_args(cluster="example-dev-gke1")
        return env.cluster_spec(spec, outputs, a)

    def test_nothing_depends_on_a_new_environment(self):
        with open(EXAMPLE_CLUSTER, encoding="utf-8") as f:
            others = {"example-gce-dev-gke1.json": json.load(f)}
        self.assertEqual(env.dependents(example(), "network", {}, others), [])
        self.assertEqual(env.dependents(example(), "dns", {}, others), [])

    def test_a_cluster_on_the_network(self):
        found = env.dependents(example(), "network", {}, {"example-dev-gke1.json": self.cluster()})
        self.assertEqual(len(found), 1)
        self.assertIn("clusters/example-dev-gke1.json is on network dev-vpc", found[0])

    def test_same_network_name_in_another_project_is_not_ours(self):
        c = self.cluster()
        c["project"] = "acme-prod"
        self.assertEqual(env.dependents(example(), "network", {}, {"other.json": c}), [])

    def test_dns_before_network(self):
        spec = example()
        outputs = env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", {}))
        found = env.dependents(spec, "network", outputs, {})
        self.assertEqual(len(found), 1)
        self.assertIn("environment-dns with action destroy first", found[0])

    def test_a_cluster_on_the_zone(self):
        found = env.dependents(example(), "dns", {}, {"example-dev-gke1.json": self.cluster()})
        self.assertEqual(found, ["clusters/example-dev-gke1.json uses the zone dev.gcp.acme.com"])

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
        self.assertEqual(env.extra_records(sets[:2], zone), [])
        self.assertEqual(env.extra_records([], zone), [])


def env_args(**kw):
    a = {"cluster": "example-dev-gke1", "kubernetes_version": "1.36", "location": "",
         "master_cidr": "172.16.0.0/28", "system_machine_type": "e2-standard-4",
         "general_machine_type": "e2-standard-8", "node_count": 1}
    a.update(kw)
    return type("Args", (), a)()


class ClusterFile(unittest.TestCase):
    def outputs(self, spec):
        return env.merge_record(spec, {}, "network", env.unit_record(spec, "network", {}))

    def test_satisfies_the_creates_validation(self):
        spec = example()
        cluster = env.cluster_spec(spec, self.outputs(spec), env_args())
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual(cluster["project"], "acme-dev")
        self.assertEqual(cluster["location"], "europe-west1")
        self.assertEqual(cluster["zone_prefix"], "dev")
        self.assertEqual(cluster["dns_zone"], "dev.gcp.acme.com")
        self.assertEqual(cluster["dns_project"], "acme-dev")
        self.assertEqual(cluster["network"]["pods_range"], "dev-gke-pods")
        self.assertIn("general", cluster["node_pools"])

    def test_same_keys_as_the_example_cluster(self):
        with open(EXAMPLE_CLUSTER, encoding="utf-8") as f:
            shipped = json.load(f)
        self.assertEqual(create_cluster.validate(shipped), [], "the shipped example cluster file")
        spec = example()
        cluster = env.cluster_spec(spec, self.outputs(spec), env_args())
        # dns_project is the one key more: optional, and written here.
        self.assertNotIn("dns_project", shipped)
        self.assertEqual(set(cluster), set(shipped) | {"dns_project"})
        self.assertEqual(set(cluster["network"]), set(shipped["network"]))

    def test_on_an_existing_network(self):
        spec = example()
        spec["network"] = existing_network()
        cluster = env.cluster_spec(spec, self.outputs(spec), env_args(location="europe-west1-b"))
        self.assertEqual(create_cluster.validate(cluster), [])
        self.assertEqual(cluster["network"]["network"], "client-vpc")
        self.assertEqual(cluster["location"], "europe-west1-b")

    def test_bad_inputs_are_caught_by_the_creates_validation(self):
        spec = example()
        cluster = env.cluster_spec(spec, self.outputs(spec), env_args(kubernetes_version="1.36.2", master_cidr="172.16.0.0/24"))
        errors = create_cluster.validate(cluster)
        self.assertTrue(any("kubernetes_version" in e for e in errors))
        self.assertTrue(any("master_cidr" in e for e in errors))

    def test_needs_the_network_recorded(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            env.cluster_spec(example(), {}, env_args())
        self.assertIn("records no network", out.getvalue())

    def test_master_cidr_clash(self):
        spec = example()
        first = env.cluster_spec(spec, self.outputs(spec), env_args())
        second = env.cluster_spec(spec, self.outputs(spec), env_args(cluster="example-dev-gke2"))
        self.assertEqual(len(env.master_cidr_clashes(second, {"example-dev-gke1.json": first})), 1)
        third = env.cluster_spec(spec, self.outputs(spec), env_args(cluster="example-dev-gke3", master_cidr="172.16.0.16/28"))
        self.assertEqual(env.master_cidr_clashes(third, {"example-dev-gke1.json": first}), [])
        other = copy.deepcopy(first)
        other["project"] = "acme-prod"
        self.assertEqual(env.master_cidr_clashes(second, {"other.json": other}), [])


class DnsProject(unittest.TestCase):
    """The cluster file's optional dns_project (scripts/create_cluster.py)."""

    def shipped(self):
        with open(EXAMPLE_CLUSTER, encoding="utf-8") as f:
            return json.load(f)

    def prepare(self, cluster, runtime):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, cluster["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(cluster, f)
        a = type("A", (), {"cluster": cluster["name"], "clusters_dir": tmp, "runtime": json.dumps(runtime),
                           "out": os.path.join(tmp, "out")})()
        old = os.environ.pop("GITHUB_OUTPUT", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                create_cluster.cmd_prepare(a)
        finally:
            if old is not None:
                os.environ["GITHUB_OUTPUT"] = old
        with open(os.path.join(tmp, "out", "create.auto.tfvars.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_the_zone_external_dns_writes(self):
        spec = example()
        self.assertEqual(env.dns_project(spec), "acme-dev")
        spec["dns"]["private_zone"] = {"create": False, "managed_zone": "client-private", "project": "client-dns"}
        self.assertEqual(env.dns_project(spec), "client-dns")
        spec["dns"]["private_zone"] = {"create": False}
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "client-public", "project": "client-pub"}
        self.assertEqual(env.dns_project(spec), "client-pub")
        spec["dns"]["public_zone"] = {"create": False}
        self.assertEqual(env.dns_project(spec), "acme-dev")

    def test_validation(self):
        cluster = self.shipped()
        self.assertEqual(create_cluster.validate(cluster), [])
        cluster["dns_project"] = "acme-dev"
        self.assertEqual(create_cluster.validate(cluster), [])
        cluster["dns_project"] = "Not A Project"
        self.assertTrue(any(e.startswith("dns_project:") for e in create_cluster.validate(cluster)))

    def test_unset_is_the_workflows_project(self):
        doc = self.prepare(self.shipped(), {"dns_project": "acme-shared", "secrets_project": "acme-shared"})
        self.assertEqual(doc["runtime"]["dns_project"], "acme-shared")
        self.assertNotIn("dns_project", doc["cluster"])

    def test_set_replaces_the_workflows_project(self):
        cluster = self.shipped()
        cluster["dns_project"] = "acme-dev"
        doc = self.prepare(cluster, {"dns_project": "acme-shared", "secrets_project": "acme-shared"})
        self.assertEqual(doc["runtime"]["dns_project"], "acme-dev")
        self.assertEqual(doc["runtime"]["secrets_project"], "acme-shared")
        # The cluster variable's type (terraform/create-cluster/*/variables.tf) is as it was.
        self.assertNotIn("dns_project", doc["cluster"])


class LetsEncrypt(unittest.TestCase):
    def outputs(self, spec):
        return env.merge_record(spec, {}, "dns", env.unit_record(spec, "dns", Record.TF_DNS))

    def test_tfvars(self):
        spec = example()
        doc = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared")
        self.assertEqual(doc["hosted_zones"], {"dev": {
            "dns_zone_prefix": "dev", "public_dns_zone": "dev.gcp.acme.com",
            "project": "acme-dev", "managed_zone": "dev-gcp-public"}})
        self.assertTrue(doc["acme_use_staging"])
        self.assertEqual(doc["secrets_project"], "acme-shared")
        self.assertNotIn("min_days_remaining", doc)

    def test_secret_name_is_what_core_stack_reads(self):
        self.assertEqual(env.cert_secret_name(example()), "dev-dns-zone-certs")

    def test_renew_now(self):
        spec = example()
        doc = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", False, "acme-shared", renew_now=True)
        self.assertFalse(doc["acme_use_staging"])
        self.assertEqual(doc["min_days_remaining"], 365)

    def test_an_existing_public_zone_in_another_project(self):
        spec = example()
        spec["dns"]["public_zone"] = {"create": False, "managed_zone": "client-public", "project": "client-dns"}
        zone = env.lets_encrypt_tfvars(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared")["hosted_zones"]["dev"]
        self.assertEqual((zone["project"], zone["managed_zone"]), ("client-dns", "client-public"))

    def refused(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            env.lets_encrypt_tfvars(*args)
        return out.getvalue()

    def test_needs_the_public_zone_recorded(self):
        self.assertIn("records no public zone", self.refused(example(), {}, "platform@acme.com", True, "acme-shared"))
        spec = example()
        spec["dns"]["public_zone"] = {"create": False}
        self.assertIn("records no public zone", self.refused(spec, self.outputs(spec), "platform@acme.com", True, "acme-shared"))

    def test_needs_an_email_and_the_secrets_project(self):
        spec = example()
        self.assertIn("LETS_ENCRYPT_EMAIL", self.refused(spec, self.outputs(spec), "", True, "acme-shared"))
        self.assertIn("SECRETS_PROJECT", self.refused(spec, self.outputs(spec), "platform@acme.com", True, ""))


class CommandLine(unittest.TestCase):
    """The commands as the workflows call them, in a copy of the example files."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.envs = os.path.join(self.tmp, "environments")
        self.clusters = os.path.join(self.tmp, "clusters")
        os.makedirs(self.envs)
        os.makedirs(self.clusters)
        shutil.copy(EXAMPLE, self.envs)
        shutil.copy(EXAMPLE_CLUSTER, self.clusters)
        self.dirs = ["--environments-dir", self.envs, "--clusters-dir", self.clusters]
        self.old = os.environ.pop("GITHUB_OUTPUT", None)
        self.addCleanup(lambda: self.old is None or os.environ.__setitem__("GITHUB_OUTPUT", self.old))

    def write(self, name, doc):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return path

    def read(self, *parts):
        with open(os.path.join(self.tmp, *parts), encoding="utf-8") as f:
            return json.load(f)

    def test_the_whole_order(self):
        e = ["--environment", "example-dev", *self.dirs]
        out_dir = os.path.join(self.tmp, "build")

        self.assertEqual(run(["validate", *e])[0], 0)

        # DNS before the network is recorded: refused.
        code, out = run(["tfvars", *e, "--unit", "dns", "--out", out_dir])
        self.assertEqual(code, 1)
        self.assertIn("run environment-network", out)
        # A cluster file before the network is recorded: refused.
        code, out = run(["cluster-file", *e, "--cluster", "example-dev-gke1", "--kubernetes-version", "1.36"])
        self.assertEqual(code, 1)
        self.assertIn("records no network", out)

        # network
        self.assertEqual(run(["tfvars", *e, "--unit", "network", "--out", out_dir])[0], 0)
        self.assertEqual(self.read("build", "network.auto.tfvars.json")["environment"]["network"]["network"], "dev-vpc")
        tf = self.write("network.outputs.json", Record.TF_NETWORK)
        self.assertEqual(run(["record", *e, "--unit", "network", "--terraform-outputs", tf])[0], 0)
        self.assertEqual(self.read("environments", "example-dev.outputs.json")["network"]["subnetwork"], "dev-gke")

        # dns
        self.assertEqual(run(["tfvars", *e, "--unit", "dns", "--out", out_dir, "--runtime", "{}"])[0], 0)
        tf = self.write("dns.outputs.json", Record.TF_DNS)
        self.assertEqual(run(["record", *e, "--unit", "dns", "--terraform-outputs", tf])[0], 0)
        record = self.read("environments", "example-dev.outputs.json")
        self.assertEqual(sorted(record), ["cloud", "dns", "name", "network", "project", "region"])

        # cluster file: written once, valid for the create, never overwritten
        args = ["cluster-file", *e, "--cluster", "example-dev-gke1", "--kubernetes-version", "1.36"]
        self.assertEqual(run(args)[0], 0)
        cluster = self.read("clusters", "example-dev-gke1.json")
        self.assertEqual(create_cluster.validate(cluster), [])
        code, out = run(args)
        self.assertEqual(code, 1)
        self.assertIn("never overwritten", out)
        # a second cluster needs its own control plane range
        code, out = run(["cluster-file", *e, "--cluster", "example-dev-gke2", "--kubernetes-version", "1.36"])
        self.assertEqual(code, 1)
        self.assertIn("overlaps", out)
        self.assertFalse(os.path.exists(os.path.join(self.clusters, "example-dev-gke2.json")))

        # the create's own prepare accepts the generated file
        with contextlib.redirect_stdout(io.StringIO()):
            a = type("A", (), {"cluster": "example-dev-gke1", "clusters_dir": self.clusters,
                               "runtime": "{}", "out": os.path.join(self.tmp, "create")})()
            create_cluster.cmd_prepare(a)
        self.assertEqual(self.read("create", "create.auto.tfvars.json")["cluster"]["name"], "example-dev-gke1")

        # teardown, in reverse. The network first: refused (cluster, and DNS).
        code, out = run(["guard", *e, "--unit", "network"])
        self.assertEqual(code, 1)
        self.assertIn("clusters/example-dev-gke1.json is on network", out)
        self.assertIn("environment-dns with action destroy first", out)
        # DNS: refused for the cluster file and a record left in the zone.
        sets = self.write("records.json", [
            {"name": "dev.gcp.acme.com.", "type": "NS"},
            {"name": "dev.gcp.acme.com.", "type": "SOA"},
            {"name": "argocd.dev.gcp.acme.com.", "type": "A"}])
        code, out = run(["guard", *e, "--unit", "dns", "--record-sets", sets])
        self.assertEqual(code, 1)
        self.assertIn("uses the zone", out)
        self.assertIn("argocd.dev.gcp.acme.com. A", out)
        # force goes on, and says what it is overriding
        code, out = run(["guard", *e, "--unit", "dns", "--record-sets", sets, "--force"])
        self.assertEqual(code, 0)
        self.assertIn("::warning::", out)
        self.assertEqual(run(["records", *e, "--record-sets", sets]), (0, "argocd.dev.gcp.acme.com.\tA\n"))

        # with the cluster gone and the zone empty: DNS, then the network
        os.remove(os.path.join(self.clusters, "example-dev-gke1.json"))
        empty = self.write("empty.json", [{"name": "dev.gcp.acme.com.", "type": "NS"}])
        self.assertEqual(run(["guard", *e, "--unit", "dns", "--record-sets", empty])[0], 0)
        self.assertEqual(run(["tfvars", *e, "--unit", "dns", "--out", out_dir, "--destroy"])[0], 0)
        self.assertEqual(run(["record", *e, "--unit", "dns", "--destroyed"])[0], 0)
        self.assertNotIn("dns", self.read("environments", "example-dev.outputs.json"))
        self.assertEqual(run(["guard", *e, "--unit", "network"])[0], 0)
        self.assertEqual(run(["record", *e, "--unit", "network", "--destroyed"])[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.envs, "example-dev.outputs.json")))

    def test_file_name_and_name_need_not_match(self):
        shutil.copy(EXAMPLE, os.path.join(self.envs, "other.json"))
        code, out = run(["validate", "--environment", "other", *self.dirs])
        self.assertEqual(code, 0)
        self.assertIn("dev.gcp.acme.com", out)

    def test_messages_name_the_file_not_the_name(self):
        code, out = run(["tfvars", "--environment", "example-dev", *self.dirs, "--unit", "dns",
                         "--out", os.path.join(self.tmp, "build")])
        self.assertEqual(code, 1)
        self.assertIn("environments/example-dev.outputs.json records no network", out)

    def test_bad_file_name(self):
        code, out = run(["validate", "--environment", "../x", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("Not an environment file name", out)

    def test_missing_file(self):
        code, out = run(["validate", "--environment", "nope", *self.dirs])
        self.assertEqual(code, 1)
        self.assertIn("not found", out)

    def test_every_problem_is_listed_before_anything_runs(self):
        spec = example()
        spec["network"] = {"create": False}
        with open(os.path.join(self.envs, "example-dev.json"), "w", encoding="utf-8") as f:
            json.dump(spec, f)
        code, out = run(["tfvars", "--environment", "example-dev", *self.dirs, "--unit", "network",
                         "--out", os.path.join(self.tmp, "build")])
        self.assertEqual(code, 1)
        self.assertIn("nat.create is true", out)
        self.assertIn("dns.private_zone.create is true", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "build")))


if __name__ == "__main__":
    unittest.main()
