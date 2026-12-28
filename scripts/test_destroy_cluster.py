#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Tests for scripts/destroy_cluster.py, and for what the cluster's destroy asks
of scripts/create_cluster.py.

    python3 scripts/test_destroy_cluster.py     (or: python3 -m unittest discover scripts)

Standard library only. Nothing here reaches Google Cloud, GitHub or a cluster.
"""
import contextlib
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
import destroy_cluster as dc  # noqa: E402

EXAMPLE_CLUSTER = os.path.join(ROOT, "clusters", "examples", "example-gce-dev-gke1.json")
DISK = "projects/acme-dev/zones/europe-west1-b/disks/pvc-"


def service(namespace, name, kind="ClusterIP"):
    return {"metadata": {"namespace": namespace, "name": name}, "spec": {"type": kind}}


def claim(namespace, name):
    return {"metadata": {"namespace": namespace, "name": name}}


def volume(name, policy, claimed="", size="10Gi", disk=None, driver=dc.PD_DRIVER):
    spec = {"persistentVolumeReclaimPolicy": policy, "capacity": {"storage": size},
            "csi": {"driver": driver, "volumeHandle": disk or DISK + name}}
    if claimed:
        namespace, claim_name = claimed.split("/")
        spec["claimRef"] = {"namespace": namespace, "name": claim_name}
    return {"metadata": {"name": name}, "spec": spec}


def lists(services=(), claims=(), volumes=()):
    return {"items": list(services)}, {"items": list(claims)}, {"items": list(volumes)}


CLUSTER = lists(
    services=[service("traefik", "traefik", "LoadBalancer"), service("traefik", "metrics"),
              service("argocd", "argo-cd-server")],
    claims=[claim("elastic", "data-es-0"), claim("redis", "redis-data"), claim("kube-system", "odd")],
    volumes=[volume("a", "Retain", "elastic/data-es-0", "100Gi"), volume("b", "Delete", "redis/redis-data"),
             volume("c", "Delete", "kube-system/odd"), volume("d", "Retain")],
)


class Plan(unittest.TestCase):
    def test_load_balancer_services_only(self):
        self.assertEqual(dc.plan(*CLUSTER)["load_balancers"], ["traefik/traefik"])

    def test_a_namespace_with_a_claim_goes_and_the_system_ones_never_do(self):
        doc = dc.plan(*CLUSTER)
        self.assertEqual(doc["namespaces"], ["elastic", "redis"])
        self.assertEqual(doc["claims"], ["kube-system/odd"])
        for namespace in dc.PROTECTED_NAMESPACES:
            self.assertNotIn(namespace, dc.plan(*lists(claims=[claim(namespace, "x")]))["namespaces"])

    def test_retained_disks_are_kept_by_default(self):
        doc = dc.plan(*CLUSTER)
        self.assertEqual([v["name"] for v in doc["kept"]], ["a"])
        self.assertEqual([v["name"] for v in doc["deleted"]], ["b", "c"])
        self.assertEqual(doc["set_delete"], [])

    def test_retained_disks_go_when_asked(self):
        doc = dc.plan(*CLUSTER, delete_retained=True)
        self.assertEqual(doc["kept"], [])
        self.assertEqual(doc["set_delete"], ["a"])
        self.assertEqual([v["name"] for v in doc["deleted"]], ["a", "b", "c"])

    def test_a_volume_no_claim_took_is_left_out(self):
        for retained in (False, True):
            doc = dc.plan(*CLUSTER, delete_retained=retained)
            self.assertNotIn("d", [v["name"] for v in doc["kept"] + doc["deleted"]] + doc["set_delete"])

    def test_a_released_retained_volume_is_still_kept_or_deleted(self):
        # Its claim is gone, the volume and its disk are not.
        gone = lists(volumes=[volume("a", "Retain", "elastic/data-es-0")])
        self.assertEqual([v["name"] for v in dc.plan(*gone)["kept"]], ["a"])
        self.assertEqual(dc.plan(*gone, delete_retained=True)["set_delete"], ["a"])

    def test_an_empty_cluster(self):
        doc = dc.plan(*lists())
        self.assertEqual({k: v for k, v in doc.items() if v}, {})

    def test_the_plan_reads_as_text(self):
        text = "\n".join(dc.describe(dc.plan(*CLUSTER)))
        self.assertIn("traefik/traefik", text)
        self.assertIn("Disks KEPT", text)
        self.assertIn("a (100Gi, claim elastic/data-es-0, policy Retain): " + DISK + "a", text)
        self.assertIn("Disks kept: none", "\n".join(dc.describe(dc.plan(*CLUSTER, delete_retained=True), True)))


class Disks(unittest.TestCase):
    def test_the_command_that_deletes_a_kept_disk(self):
        self.assertEqual(dc.delete_command(DISK + "a"),
                         "gcloud compute disks delete pvc-a --project acme-dev --zone europe-west1-b")
        self.assertEqual(dc.delete_command("projects/acme-dev/regions/europe-west1/disks/r"),
                         "gcloud compute disks delete r --project acme-dev --region europe-west1")

    def test_what_is_not_a_google_cloud_disk_has_no_command(self):
        self.assertEqual(dc.delete_command(""), "")
        self.assertEqual(dc.disk_of(volume("x", "Retain", "a/b", driver="nfs.csi.k8s.io")), "")
        self.assertEqual(dc.disk_of({"metadata": {"name": "x"}, "spec": {}}), "")

    def test_the_kept_report_names_each_disk_and_its_command(self):
        lines = dc.kept_report(dc.plan(*CLUSTER))
        self.assertEqual(len(lines), 2)
        self.assertIn(DISK + "a", lines[0])
        self.assertEqual(lines[1].strip(), dc.delete_command(DISK + "a"))
        self.assertEqual(dc.kept_report(dc.plan(*CLUSTER, delete_retained=True)), [])


class Remaining(unittest.TestCase):
    def test_everything_at_the_start(self):
        left = dc.remaining(dc.plan(*CLUSTER), *CLUSTER)
        self.assertEqual(left["load_balancers"], ["traefik/traefik"])
        self.assertEqual(len(left["claims"]), 3)
        self.assertEqual(left["volumes"], ["b", "c"])

    def test_a_kept_volume_is_not_waited_for(self):
        doc = dc.plan(*CLUSTER)
        after = lists(services=[service("argocd", "argo-cd-server")],
                      volumes=[volume("a", "Retain", "elastic/data-es-0"), volume("d", "Retain")])
        self.assertEqual({k: v for k, v in dc.remaining(doc, *after).items() if v}, {})

    def test_a_retained_volume_is_waited_for_when_its_disk_was_to_go(self):
        doc = dc.plan(*CLUSTER, delete_retained=True)
        after = lists(volumes=[volume("a", "Delete", "elastic/data-es-0")])
        self.assertEqual(dc.remaining(doc, *after)["volumes"], ["a"])

    def test_a_load_balancer_made_since_is_not_waited_for(self):
        doc = dc.plan(*lists())
        after = lists(services=[service("x", "new", "LoadBalancer")])
        self.assertEqual(dc.remaining(doc, *after)["load_balancers"], [])


def txt(name, owner):
    return {"name": name, "type": "TXT",
            "rrdatas": [f'"heritage=external-dns,external-dns/owner={owner},external-dns/resource=service/t/t"']}


def record(name, kind):
    return {"name": name, "type": kind, "rrdatas": ["10.0.0.9"]}


ZONE = "gce-dev.client.example.com."
RECORDS = [
    record(ZONE, "NS"), record(ZONE, "SOA"),
    record(f"argocd.{ZONE}", "A"), txt(f"a-argocd.{ZONE}", "gke1"),
    record(f"old.{ZONE}", "CNAME"), txt(f"old.{ZONE}", "gke1"),               # the older format
    record(f"other.{ZONE}", "A"), txt(f"a-other.{ZONE}", "gke2"),             # another cluster's
    record(f"hand.{ZONE}", "A"),                                              # made by hand
    {"name": f"note.{ZONE}", "type": "TXT", "rrdatas": ['"v=spf1 -all"']},    # no ownership record
]


class DnsRecords(unittest.TestCase):
    def test_only_this_clusters_records_and_their_ownership_records(self):
        self.assertEqual(dc.owned_records(RECORDS, "gke1"), sorted([
            (f"argocd.{ZONE}", "A"), (f"a-argocd.{ZONE}", "TXT"),
            (f"old.{ZONE}", "CNAME"), (f"old.{ZONE}", "TXT")]))

    def test_another_cluster_owns_nothing_here(self):
        self.assertEqual(dc.owned_records(RECORDS, "gke3"), [])
        self.assertEqual(dc.owned_records(RECORDS, "gke"), [])      # a name that only begins the same

    def test_a_record_another_cluster_also_stands_for_is_left(self):
        # Both clusters vouch for one name: the record stays, this cluster's ownership record goes.
        records = [record(f"app.{ZONE}", "A"), txt(f"a-app.{ZONE}", "gke1"), txt(f"app.{ZONE}", "gke2")]
        self.assertEqual(dc.owned_records(records, "gke1"), [(f"a-app.{ZONE}", "TXT")])

    def test_an_ownership_record_whose_record_is_gone(self):
        self.assertEqual(dc.owned_records([txt(f"a-gone.{ZONE}", "gke1")], "gke1"), [(f"a-gone.{ZONE}", "TXT")])

    def test_a_host_named_like_a_type_prefix(self):
        # "a-team" is a host of its own, with the older format's ownership record.
        records = [record(f"a-team.{ZONE}", "A"), txt(f"a-team.{ZONE}", "gke1")]
        self.assertEqual(dc.owned_records(records, "gke1"), [(f"a-team.{ZONE}", "A"), (f"a-team.{ZONE}", "TXT")])

    def test_an_empty_zone(self):
        self.assertEqual(dc.owned_records([], "gke1"), [])
        self.assertEqual(dc.owned_records(None, "gke1"), [])

    def test_the_zones_with_the_clusters_dns_name(self):
        zones = [{"name": "gce-dev-public", "dnsName": ZONE}, {"name": "gce-dev-private", "dnsName": ZONE},
                 {"name": "other", "dnsName": "prod.client.example.com."}]
        self.assertEqual(dc.zones_for(zones, ZONE.rstrip(".")), ["gce-dev-private", "gce-dev-public"])
        self.assertEqual(dc.zones_for(zones, "nowhere.example.com"), [])
        self.assertEqual(dc.zones_for(None, ZONE), [])


class PrepareForDestroy(unittest.TestCase):
    """create_cluster.py prepare --destroy: the create's variables, and no
    refusal over another cluster file's ranges."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        with open(EXAMPLE_CLUSTER, encoding="utf-8") as f:
            self.spec = json.load(f)
        # A subnet of the cluster's own, as in a file the create writes.
        self.spec["network"] = {"create": True, "network": "client-vpc", "subnetwork": "gke1",
                                "pods_range": "gke1-pods", "block": "10.0.0.0/19",
                                "nodes_cidr": "10.0.0.0/23", "pods_cidr": "10.0.16.0/20"}
        self.name = self.spec["name"]
        self.write(self.name, self.spec)

    def write(self, name, spec):
        with open(os.path.join(self.dir, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(spec, f)

    def prepare(self, *more):
        argv = ["create_cluster.py", "prepare", "--cluster", self.name, "--clusters-dir", self.dir,
                "--runtime", json.dumps({"dns_project": "acme-dns"}), "--out", os.path.join(self.dir, "out"), *more]
        old, sys.argv = sys.argv, argv
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                create_cluster.main()
        finally:
            sys.argv = old
        return out.getvalue()

    def twin(self):
        other = dict(self.spec, name="twin")
        self.write("twin", other)
        return other

    def test_the_same_variables_as_the_create(self):
        self.prepare()
        with open(os.path.join(self.dir, "out", "create.auto.tfvars.json"), encoding="utf-8") as f:
            created = json.load(f)
        self.prepare("--destroy")
        with open(os.path.join(self.dir, "out", "create.auto.tfvars.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), created)

    def test_an_overlap_stops_a_create_and_not_a_destroy(self):
        self.twin()
        with self.assertRaises(SystemExit):
            self.prepare()
        self.prepare("--destroy")


if __name__ == "__main__":
    unittest.main()
