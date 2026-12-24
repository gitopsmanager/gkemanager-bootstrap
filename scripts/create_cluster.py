#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Steps of bootstrap-create-cluster.yml (GKE) that are not Terraform.

    prepare    validate clusters/<name>.json, write the variables every stage
               reads (build/create-cluster/create.auto.tfvars.json). The
               file's optional dns_project replaces the workflow's
               runtime.dns_project. Refused when the cluster's block
               overlaps another cluster file's

The file's network is one of two shapes. create true: the cluster's subnet and
pods range are made by the create (stage 0-network) on a block of the
environment's range; the create writes such a file itself, from an environment
(scripts/environment.py cluster-file). create false, or no create at all: the
subnet and its pods range exist, and the file names them.
    register   write clusters/<name>.outputs.json: what core-stack's install
               and arc-env-map read (cloud gcp, project, location, network)

The GKE counterpart of eksmanager-bootstrap's scripts/create_cluster.py.
Standard library only.
"""
import argparse
import ipaddress
import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$")          # GKE: 40 characters at most
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
LOCATION_RE = re.compile(r"^[a-z]+-[a-z]+[0-9](-[a-z])?$")         # region or zone
VERSION_RE = re.compile(r"^1\.[0-9]{2}$")
MACHINE_RE = re.compile(r"^[a-z][a-z0-9]*-[a-z0-9-]+$")
NS_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
RESOURCE_RE = re.compile(r"^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$")
# A zone prefix names its certificate secret as it is, on every cloud:
# lower-case letters, digits and dashes; anything else is refused, never rewritten.
PREFIX_RE = re.compile(r"^[a-z0-9-]+$")

SPEC_KEYS = {"name", "project", "location", "zone_prefix", "dns_zone", "dns_project", "kubernetes_version",
             "network", "node_pools", "global_namespaces"}
# Optional: global_namespaces (default none), and dns_project, the Cloud DNS
# zone's project (default the workflow's: the setting DNS_PROJECT,
# else SECRETS_PROJECT).
OPTIONAL_KEYS = {"global_namespaces", "dns_project"}
NETWORK_KEYS = {"create", "project", "network", "subnetwork", "pods_range", "services_range", "master_cidr",
                "block", "nodes_cidr", "pods_cidr", "services_cidr"}
# What a file with create true holds on top of the names: the cluster's block
# and the two ranges cut from it.
BLOCK_KEYS = ("block", "nodes_cidr", "pods_cidr")
POOL_KEYS = {"machine_type", "count", "disk_size", "spot"}


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def load_json(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        fail(f"{what} not found: {path}")
    except json.JSONDecodeError as e:
        fail(f"{what} is not valid JSON ({path}): {e}")


def gh_output(**kv):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")


def region_of(location):
    """A location's region: itself, or a zone's without its letter."""
    return re.sub(r"-[a-z]$", "", str(location))


def cluster_ranges(spec):
    """The address ranges a cluster file holds for itself (create true), as
    networks; an empty list for a file that names an existing subnet."""
    net = spec.get("network") if isinstance(spec, dict) else None
    if not isinstance(net, dict):
        return []
    out = []
    for k in BLOCK_KEYS + ("services_cidr",):
        try:
            out.append(ipaddress.ip_network(str(net.get(k, ""))))
        except ValueError:
            continue
    return out


def validate_network(net):
    """Problems in a cluster file's network object."""
    errors = []
    extra = set(net) - NETWORK_KEYS
    if extra:
        errors.append(f"network: unknown keys {sorted(extra)}")
    create = net.get("create", False)
    if not isinstance(create, bool):
        errors.append("network.create: true or false")
        create = False
    for k in ("network", "subnetwork", "pods_range"):
        if not RESOURCE_RE.match(str(net.get(k, ""))):
            errors.append(f"network.{k}: a Google Cloud resource name (the VPC, the cluster's subnet, and the "
                          f"subnet's secondary range for pods)")
    if "project" in net and not PROJECT_RE.match(str(net["project"])):
        errors.append(f"network.project: not a Google Cloud project ID: {net['project']!r} (the network's project, "
                      f"when it is not the cluster's)")
    if "master_cidr" in net:
        try:
            if ipaddress.ip_network(str(net["master_cidr"])).prefixlen != 28:
                errors.append("network.master_cidr must be a /28")
        except ValueError:
            errors.append("network.master_cidr: a /28 for the control plane, e.g. 172.16.0.0/28; leave the key out "
                          "and the control plane takes an address from the cluster's subnet")
    if not create:
        if "services_range" in net and not RESOURCE_RE.match(str(net["services_range"])):
            errors.append("network.services_range: the subnet's secondary range for services; leave the key out "
                          "and GKE uses its own managed range")
        named = [k for k in BLOCK_KEYS + ("services_cidr",) if k in net]
        if named:
            errors.append(f"network: {named} are only for a subnet the create makes (create true); with an "
                          f"existing subnet leave them out")
        return errors
    if "services_range" in net:
        errors.append("network.services_range: not with create true (the create names the range itself, "
                      "<subnetwork>-services, when the file holds services_cidr)")
    ranges = {}
    for k in BLOCK_KEYS:
        try:
            ranges[k] = ipaddress.ip_network(str(net.get(k, "")))
        except ValueError:
            errors.append(f"network.{k}: required with create true: an IPv4 range")
    if len(ranges) == len(BLOCK_KEYS):
        block, nodes, pods = (ranges[k] for k in BLOCK_KEYS)
        if any(r.version != 4 for r in (block, nodes, pods)):
            errors.append("network: IPv4 ranges only")
        else:
            if not (nodes.subnet_of(block) and pods.subnet_of(block)):
                errors.append("network: nodes_cidr and pods_cidr must be inside block")
            if nodes.overlaps(pods):
                errors.append("network: nodes_cidr and pods_cidr overlap")
            if nodes.prefixlen > 26:
                errors.append("network.nodes_cidr: a /26 or larger")
            if pods.prefixlen > 21:
                errors.append("network.pods_cidr: a /21 or larger (each node takes a /24 of it)")
            # A Services range of the cluster's own, from the free part of its
            # block: a file the create writes holds one. Without the key GKE
            # uses its managed range.
            if "services_cidr" in net:
                try:
                    services = ipaddress.ip_network(str(net["services_cidr"]))
                    if not services.subnet_of(block) or services.overlaps(nodes) or services.overlaps(pods):
                        errors.append("network.services_cidr: inside block, and apart from nodes_cidr and pods_cidr")
                    elif services.prefixlen > 24:
                        errors.append("network.services_cidr: a /24 or larger")
                except (ValueError, TypeError):
                    errors.append("network.services_cidr: an IPv4 range, e.g. the block's second /22; leave the key "
                                  "out and GKE uses its own managed range")
    return errors


def block_clashes(cluster, others):
    """Other cluster files (name -> spec) holding a range that overlaps one of
    this cluster's."""
    mine = cluster_ranges(cluster)
    out = []
    for fname, c in sorted(others.items()):
        if isinstance(c, dict) and c.get("name") == cluster.get("name"):
            continue
        if any(a.overlaps(b) for a in mine for b in cluster_ranges(c) if a.version == b.version):
            out.append(fname)
    return out


def other_cluster_files(clusters_dir, cluster):
    """Every other clusters/<name>.json (not the .outputs.json records)."""
    out = {}
    for fname in sorted(os.listdir(clusters_dir)):
        if not fname.endswith(".json") or fname.endswith(".outputs.json") or fname == f"{cluster}.json":
            continue
        try:
            with open(os.path.join(clusters_dir, fname), encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict):
            out[fname] = doc
    return out


def validate(spec):
    errors = []
    extra = set(spec) - SPEC_KEYS
    if extra:
        errors.append(f"unknown keys {sorted(extra)}")
    for k in sorted(SPEC_KEYS - OPTIONAL_KEYS - set(spec)):
        errors.append(f"missing {k}")
    if errors:
        return errors
    if not NAME_RE.match(spec["name"]):
        errors.append("name: lowercase letters, digits and hyphens, 2-40 characters, starting with a letter")
    if not PROJECT_RE.match(spec["project"]):
        errors.append(f"project: not a Google Cloud project ID: {spec['project']!r}")
    if not LOCATION_RE.match(spec["location"]):
        errors.append(f"location: a region (europe-west1) or a zone (europe-west1-b), got {spec['location']!r}")
    if not VERSION_RE.match(str(spec["kubernetes_version"])):
        errors.append("kubernetes_version: major.minor, e.g. 1.36")
    if not PREFIX_RE.fullmatch(str(spec["zone_prefix"])):
        errors.append(f"zone_prefix: lower-case letters, digits and '-' only, got {spec['zone_prefix']!r}")
    if not str(spec["dns_zone"]).endswith(".") and "." not in str(spec["dns_zone"]):
        errors.append("dns_zone: a DNS name, e.g. gce-dev.client.example.com")
    if "dns_project" in spec and not PROJECT_RE.match(str(spec["dns_project"])):
        errors.append(f"dns_project: not a Google Cloud project ID: {spec['dns_project']!r} "
                      "(the Cloud DNS zone's project; leave the key out for the repository's DNS_PROJECT)")
    net = spec["network"]
    if not isinstance(net, dict):
        errors.append("network must be an object")
    else:
        errors += validate_network(net)
    pools = spec["node_pools"]
    if not isinstance(pools, dict) or not pools:
        errors.append("node_pools: at least one pool")
    else:
        for name, pool in pools.items():
            if not RESOURCE_RE.match(name):
                errors.append(f"node_pools.{name}: pool names are Google Cloud resource names")
            if not isinstance(pool, dict):
                errors.append(f"node_pools.{name} must be an object")
                continue
            extra = set(pool) - POOL_KEYS
            if extra:
                errors.append(f"node_pools.{name}: unknown keys {sorted(extra)}")
            if not MACHINE_RE.match(str(pool.get("machine_type", ""))):
                errors.append(f"node_pools.{name}.machine_type: e.g. e2-standard-4")
            if not isinstance(pool.get("count"), int) or pool["count"] < 0:
                errors.append(f"node_pools.{name}.count: a whole number of nodes per zone")
            if not isinstance(pool.get("disk_size"), int) or pool["disk_size"] < 30:
                errors.append(f"node_pools.{name}.disk_size: GB, at least 30")
            if "spot" in pool and not isinstance(pool["spot"], bool):
                errors.append(f"node_pools.{name}.spot: true or false")
        if "general" not in pools:
            errors.append("node_pools: a pool named general (Traefik runs on sku=general nodes)")
    for ns in spec.get("global_namespaces", []):
        if not NS_RE.match(str(ns)):
            errors.append(f"global_namespaces: {ns!r} is not a namespace name")
    return errors


def cmd_prepare(a):
    spec = load_json(os.path.join(a.clusters_dir, f"{a.cluster}.json"), "Cluster file")
    if spec.get("name") != a.cluster:
        fail(f"clusters/{a.cluster}.json names the cluster {spec.get('name')!r}")
    errors = validate(spec)
    if errors:
        for e in errors:
            print(f"::error::clusters/{a.cluster}.json: {e}")
        sys.exit(1)
    clashes = block_clashes(spec, other_cluster_files(a.clusters_dir, a.cluster))
    if clashes:
        fail(f"clusters/{a.cluster}.json: its block {spec['network'].get('block')} overlaps the ranges of "
             f"{', '.join('clusters/' + c for c in clashes)}. Two clusters cannot share addresses: give one of "
             f"them another block of its environment's range")
    runtime = json.loads(a.runtime)
    # The zone's project, when the cluster file names it: instead of the
    # workflow's (DNS_PROJECT). It reaches the stages as runtime.dns_project,
    # where 3-platform grants external-dns its role; the cluster variable is
    # as it was. Without the key nothing changes.
    dns_project = spec.pop("dns_project", None)
    if dns_project:
        runtime["dns_project"] = dns_project
    spec.setdefault("global_namespaces", [])
    # The network as every stage reads it: each key present.
    net = spec["network"]
    net.setdefault("create", False)
    net.setdefault("project", spec["project"])
    net["region"] = region_of(spec["location"])
    for k in ("services_range", "master_cidr", "services_cidr") + BLOCK_KEYS:
        net.setdefault(k, "")
    # A Services range the create makes is named after the cluster's subnet.
    if net["create"] and net["services_cidr"]:
        net["services_range"] = f"{net['subnetwork']}-services"
    for pool in spec["node_pools"].values():
        pool.setdefault("spot", False)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "create.auto.tfvars.json"), "w", encoding="utf-8") as f:
        json.dump({"cluster": spec, "runtime": runtime}, f, indent=2)
    gh_output(project=spec["project"], location=spec["location"], network_create=str(net["create"]).lower(),
              network_project=net["project"])
    print(f"{a.cluster}: {spec['project']} {spec['location']}, Kubernetes {spec['kubernetes_version']}, "
          f"pools {', '.join(spec['node_pools'])}")


def cmd_register(a):
    spec = load_json(os.path.join(a.clusters_dir, f"{a.cluster}.json"), "Cluster file")
    outputs = load_json(a.terraform_outputs, "Terraform outputs")

    def out(k):
        v = outputs.get(k, {})
        return v.get("value") if isinstance(v, dict) else v

    record = {
        "cloud": "gcp",
        "project": spec["project"],
        "location": spec["location"],
        "kubernetes_version": spec["kubernetes_version"],
        "network": out("network"),
        "network_project": out("network_project"),
        "subnetwork": out("subnetwork"),
        "dns_endpoint": out("dns_endpoint"),
        "workload_pool": out("workload_pool"),
    }
    path = os.path.join(a.clusters_dir, f"{a.cluster}.outputs.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
        f.write("\n")
    print(f"Wrote {path}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("prepare")
    s.add_argument("--cluster", required=True)
    s.add_argument("--clusters-dir", default="clusters")
    s.add_argument("--runtime", required=True, help="JSON object of values from the workflow")
    s.add_argument("--out", default="build/create-cluster")
    s.set_defaults(fn=cmd_prepare)
    s = sub.add_parser("register")
    s.add_argument("--cluster", required=True)
    s.add_argument("--clusters-dir", default="clusters")
    s.add_argument("--terraform-outputs", required=True)
    s.set_defaults(fn=cmd_register)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
