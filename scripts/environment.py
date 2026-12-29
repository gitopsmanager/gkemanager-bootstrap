#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Steps of shared services (scripts/shared-services.sh and the build it starts),
of the environment workflows (environment-dns.yml, lets-encrypt.yml) and of
the create's first step (bootstrap-create-cluster.yml) that are not Terraform.

Shared services, one file (shared-services/shared-services.json):

    shared-validate  check the file, and every environment file against it
    shared-tfvars    validate, then write the variables terraform/shared-services
                     reads (build/environment/shared-services.auto.tfvars.json)
    shared-guard     before a destroy: refuse when a cluster file is on the
                     network or an environment's private zone is attached to it
    shared-record    write shared-services/shared-services.outputs.json from
                     Terraform's outputs (and the resolver's addresses), or
                     remove it after a destroy

An environment, one file each (environments/<environment>.json):

    validate      check the file, against the shared services file too
    tfvars        validate, then write the variables the dns unit reads
                  (build/environment/dns.auto.tfvars.json)
    guard         before a destroy: refuse when something still depends on the
                  zones (a clusters/*.json on the zone, records left in a zone)
    records       list a zone's record sets other than its own NS and SOA
                  (what a forced destroy deletes first)
    record        write the dns section of environments/<env>.outputs.json
                  from Terraform's outputs, or take it out after a destroy
    cluster-file  write clusters/<cluster>.json for a new cluster of the
                  environment: the next free block of the environment's
                  range, the network's names, the pools; checked with the
                  create's own validation (scripts/create_cluster.py)
    lets-encrypt-tfvars
                  the variables terraform/lets-encrypt reads for the
                  environment's public zone (lets-encrypt.yml)

The layout. There is ONE network, described by the shared services file: the
VPC, the shared services subnet (where the runner is), one Cloud NAT, and the
inbound DNS addresses (the resolver). It may sit in a network project of its
own, shared out to the other projects (Shared VPC), or in the shared services
project (network_project left out: one project for everything works too).

An environment is a project, a range of that network (network.cidr) and two
Cloud DNS zones (<name>.gcp.<domain>, public and private). It makes no network
of its own. Each cluster of the environment takes the next free /19 block of
the range: a subnet for its nodes and a secondary range for its pods, made by
the create (terraform/create-cluster/0-network).

Every piece that is made has `create`: true makes it here, false names the
existing one instead (or none). --environment is the file's stem
(environments/<stem>.json), which also keys the state and the record; `name`
inside the file names the resources and the zone, and need not be the stem.
Standard library only.
"""
import argparse
import glob
import ipaddress
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import create_cluster  # noqa: E402  (the create's validation, for cluster-file)

# The name is also the zone prefix, which names the certificate secret
# (gkemanagerzones-<name>-dns-zone-certs) and prefixes every resource made here: short.
NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,18}[a-z0-9])?$")
# The file's stem: the workflows' `environment` input, the state key and the
# record's name.
STEM_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")
DOMAIN_RE = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
PROJECT_RE = create_cluster.PROJECT_RE
REGION_RE = re.compile(r"^[a-z]+-[a-z]+[0-9]$")
RESOURCE_RE = create_cluster.RESOURCE_RE

SPEC_KEYS = {"name", "domain", "project", "region", "network", "dns"}
# network is optional: an environment whose clusters all name subnets that
# exist already has no range of its own.
OPTIONAL_KEYS = {"network"}
ENV_NETWORK_KEYS = {"cidr"}
DNS_KEYS = {"public_zone", "private_zone"}
ZONE_CREATE_KEYS = {"create"}
ZONE_EXISTING_KEYS = {"create", "managed_zone", "project"}

# The shared services file.
SHARED_KEYS = {"name", "project", "network_project", "region", "network", "nat", "resolver", "runner",
               "lets_encrypt"}
SHARED_OPTIONAL_KEYS = {"network_project", "lets_encrypt"}
# The certificate job: a switch and, optionally, when it runs by itself.
LETS_ENCRYPT_KEYS = {"create", "schedule"}
LETS_ENCRYPT_SCHEDULE = "17 3 * * 1"  # Mondays 03:17 UTC, as on Azure
CRON_RE = re.compile(r"^(\S+\s+){4}\S+$")
SHARED_NETWORK_CREATE_KEYS = {"create", "range", "cidr"}
SHARED_NETWORK_EXISTING_KEYS = {"create", "range", "network", "subnetwork"}
SWITCH_KEYS = {"create"}
RUNNER_KEYS = {"create", "github_org", "labels", "cpu", "memory"}
ORG_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
RUNNER_LABELS = ["gom-gcp-long", "gom-gcp-adhoc"]
# The runner's GitHub App, as scripts/create-apps.sh stores it in the shared
# services project's Secret Manager.
RUNNER_APP_SECRET = "gom-runner-github-app"

# A cluster's block of its environment's range, and what is cut from it: the
# nodes' subnet (the first /23, about 500 addresses) and the pods' secondary
# range (the upper half, a /20: every node takes a /24 of it for up to 110
# pods, so 16 nodes). The rest of the block stays free.
BLOCK_PREFIX = 19
NODES_PREFIX = 23
PODS_PREFIX = 20
SERVICES_PREFIX = 22

UNITS = ("dns",)
SHARED_DIR = "shared-services"
SHARED_STEM = "shared-services"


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


def write_json(path, doc):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")


def gh_output(**kv):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")


# ------------------------------------------------------------------ names
def dns_name(spec):
    """The environment's zone, public and private alike: <name>.gcp.<domain>."""
    return f"{spec['name']}.gcp.{spec['domain']}"


def shared_network(shared):
    """The one network, as the shared services file describes it: its project,
    its name and the shared services subnet. Made by the shared services unit
    (named after the file's name) or the existing ones the file names."""
    net = shared["network"]
    project = shared.get("network_project") or shared["project"]
    if net["create"]:
        n = shared["name"]
        return {"project": project, "network": f"{n}-vpc", "subnetwork": f"{n}-shared-services"}
    return {"project": project, "network": net["network"], "subnetwork": net["subnetwork"]}


def _network(value):
    """An IPv4 network, or None."""
    try:
        n = ipaddress.ip_network(str(value))
    except ValueError:
        return None
    return n if n.version == 4 else None


def zone_names(spec):
    """Each zone's Cloud DNS managed zone name and project: made here, the
    existing one the file names, or None."""
    out = {}
    for kind in ("public", "private"):
        z = spec["dns"][f"{kind}_zone"]
        if z["create"]:
            out[kind] = {"managed_zone": f"{spec['name']}-gcp-{kind}", "project": spec["project"]}
        elif z.get("managed_zone"):
            out[kind] = {"managed_zone": z["managed_zone"], "project": z.get("project") or spec["project"]}
        else:
            out[kind] = None
    return out


def dns_project(spec):
    """The project of the zone external-dns writes: the private zone's (its
    default on Google Cloud), else the public zone's, else the environment's."""
    zones = zone_names(spec)
    return (zones["private"] or zones["public"] or {}).get("project") or spec["project"]


# -------------------------------------------------------------- validation
def _is_bool(obj, key):
    return isinstance(obj, dict) and isinstance(obj.get(key), bool)


def validate_shared(shared):
    """Every problem in the shared services file. An empty list means it is
    safe to start."""
    errors = []
    if not isinstance(shared, dict):
        return ["must be a JSON object"]
    extra = set(shared) - SHARED_KEYS
    if extra:
        errors.append(f"unknown keys {sorted(extra)}")
    for k in sorted(SHARED_KEYS - SHARED_OPTIONAL_KEYS - set(shared)):
        errors.append(f"missing {k}")
    if errors:
        return errors

    if not NAME_RE.match(str(shared["name"])):
        errors.append("name: lower-case letters, digits and '-', 1-20 characters, starting with a letter "
                      "(it prefixes the network, the NAT and the runner)")
    for k in ("project", "network_project"):
        if k in shared and not PROJECT_RE.match(str(shared[k])):
            errors.append(f"{k}: not a Google Cloud project ID: {shared[k]!r}")
    if not REGION_RE.match(str(shared["region"])):
        errors.append(f"region: a region, e.g. europe-west1, got {shared['region']!r}")

    net = shared["network"]
    if not _is_bool(net, "create"):
        errors.append("network: an object with create true or false")
    else:
        rng = _network(net.get("range")) if "range" in net else None
        if "range" in net and (rng is None or not rng.is_private or rng.prefixlen > 16):
            errors.append("network.range: a private IPv4 range of a /16 or larger, e.g. 10.80.0.0/12 (shared "
                          "services and every environment take their ranges from it)")
            rng = None
        if net["create"]:
            extra = set(net) - SHARED_NETWORK_CREATE_KEYS
            if extra:
                errors.append(f"network: unknown keys {sorted(extra)} (with create true: range and cidr; the names "
                              "are for an existing network, with create false)")
            if "range" not in net:
                errors.append("network.range: required with create true, e.g. 10.80.0.0/12")
            cidr = _network(net.get("cidr"))
            if cidr is None or not cidr.is_private or not 20 <= cidr.prefixlen <= 26:
                errors.append("network.cidr: required with create true: the shared services subnet, a private IPv4 "
                              "range between a /20 and a /26, e.g. 10.80.0.0/24")
            elif rng is not None and not cidr.subnet_of(rng):
                errors.append(f"network.cidr {cidr} is not inside network.range {rng}")
        else:
            extra = set(net) - SHARED_NETWORK_EXISTING_KEYS
            if extra:
                errors.append(f"network: unknown keys {sorted(extra)} (with create false: network and subnetwork, "
                              "the existing VPC and the subnet in the region for shared services; range is optional)")
            for k in ("network", "subnetwork"):
                if not RESOURCE_RE.match(str(net.get(k, ""))):
                    errors.append(f"network.{k}: required with create false: the existing "
                                  f"{'VPC' if k == 'network' else 'subnet for shared services'}'s name")

    for k in ("nat", "resolver"):
        if not _is_bool(shared[k], "create"):
            errors.append(f"{k}: an object with create true or false")
        elif set(shared[k]) - SWITCH_KEYS:
            errors.append(f"{k}: unknown keys {sorted(set(shared[k]) - SWITCH_KEYS)}")

    runner = shared["runner"]
    if not _is_bool(runner, "create"):
        errors.append("runner: an object with create true or false")
    else:
        extra = set(runner) - RUNNER_KEYS
        if extra:
            errors.append(f"runner: unknown keys {sorted(extra)}")
        if runner["create"] and not ORG_RE.match(str(runner.get("github_org", ""))):
            errors.append("runner.github_org: required with create true: the GitHub organization the runner "
                          "registers in (the one that owns this repository)")
        labels = runner.get("labels", RUNNER_LABELS)
        if not isinstance(labels, list) or not labels or not all(isinstance(x, str) and LABEL_RE.match(x) for x in labels):
            errors.append("runner.labels: a list of runner labels, e.g. [\"gom-gcp-long\", \"gom-gcp-adhoc\"]")
        if "cpu" in runner and str(runner["cpu"]) not in ("1", "2", "4", "8"):
            errors.append("runner.cpu: \"1\", \"2\", \"4\" or \"8\"")
        if "memory" in runner and not re.match(r"^[1-9][0-9]*(Mi|Gi)$", str(runner["memory"])):
            errors.append("runner.memory: e.g. \"4Gi\"")

    if "lets_encrypt" in shared:
        le = shared["lets_encrypt"]
        if not _is_bool(le, "create"):
            errors.append("lets_encrypt: an object with create true or false")
        else:
            extra = set(le) - LETS_ENCRYPT_KEYS
            if extra:
                errors.append(f"lets_encrypt: unknown keys {sorted(extra)}")
            if "schedule" in le and not CRON_RE.match(str(le["schedule"])):
                errors.append("lets_encrypt.schedule: a cron line of five fields in UTC, e.g. \"17 3 * * 1\"")
    return errors


def lets_encrypt_switch(shared):
    """Whether shared services makes the certificate job, and its schedule."""
    le = shared.get("lets_encrypt") or {}
    return bool(le.get("create", False)), str(le.get("schedule", LETS_ENCRYPT_SCHEDULE))


def validate(spec, shared=None, others=None):
    """Every problem in an environment file. With the shared services file
    (validated already) also what the two must agree on; with the other
    environment files ({file name: spec}) also that no two ranges overlap.
    An empty list means it is safe to start."""
    errors = []
    if not isinstance(spec, dict):
        return ["must be a JSON object"]
    extra = set(spec) - SPEC_KEYS
    if extra:
        hint = ""
        if "nat" in extra:
            hint = " (nat is the shared services file's now: there is one NAT, for the one network)"
        errors.append(f"unknown keys {sorted(extra)}{hint}")
    for k in sorted(SPEC_KEYS - OPTIONAL_KEYS - set(spec)):
        errors.append(f"missing {k}")
    if errors:
        return errors

    if not NAME_RE.match(str(spec["name"])):
        errors.append("name: lower-case letters, digits and '-', 1-20 characters, starting with a letter "
                      "(it is the DNS zone prefix and prefixes every resource)")
    if not DOMAIN_RE.match(str(spec["domain"])):
        errors.append(f"domain: a DNS domain you own, e.g. acme.com, got {spec['domain']!r}")
    if not PROJECT_RE.match(str(spec["project"])):
        errors.append(f"project: not a Google Cloud project ID: {spec['project']!r}")
    if not REGION_RE.match(str(spec["region"])):
        errors.append(f"region: a region, e.g. europe-west1, got {spec['region']!r}")

    # ---- the environment's range of the one network
    cidr = None
    if "network" in spec:
        net = spec["network"]
        if not isinstance(net, dict):
            errors.append("network: an object with cidr")
        else:
            extra = set(net) - ENV_NETWORK_KEYS
            if extra:
                errors.append(f"network: unknown keys {sorted(extra)} (only cidr: the environment's range of the one "
                              "network; the network itself is the shared services file's)")
            cidr = _network(net.get("cidr"))
            if cidr is None or not cidr.is_private:
                errors.append("network.cidr: a private IPv4 range, e.g. 10.81.0.0/16")
                cidr = None
            elif not 8 <= cidr.prefixlen <= BLOCK_PREFIX:
                errors.append(f"network.cidr: between a /8 and a /{BLOCK_PREFIX} (each cluster takes a "
                              f"/{BLOCK_PREFIX} of it; a /16 holds 8 clusters)")
                cidr = None

    dns = spec["dns"]
    if not isinstance(dns, dict) or set(dns) != DNS_KEYS:
        errors.append("dns: an object with public_zone and private_zone")
    else:
        for kind in ("public_zone", "private_zone"):
            z = dns[kind]
            if not _is_bool(z, "create"):
                errors.append(f"dns.{kind}: an object with create true or false")
                continue
            allowed = ZONE_CREATE_KEYS if z["create"] else ZONE_EXISTING_KEYS
            extra = set(z) - allowed
            if extra:
                errors.append(f"dns.{kind}: unknown keys {sorted(extra)}" +
                              (" (managed_zone and project name an existing zone, with create false)" if z["create"] else ""))
            if not z["create"]:
                if "managed_zone" in z and not RESOURCE_RE.match(str(z["managed_zone"])):
                    errors.append(f"dns.{kind}.managed_zone: the existing zone's Cloud DNS name (not its DNS name)")
                if "project" in z and not PROJECT_RE.match(str(z["project"])):
                    errors.append(f"dns.{kind}.project: not a Google Cloud project ID: {z['project']!r}")
                if "project" in z and "managed_zone" not in z:
                    errors.append(f"dns.{kind}.project: only with managed_zone")
    if errors:
        return errors

    # ---- against the shared services file
    if shared is not None:
        snet = shared["network"]
        made = snet["create"]
        if (made or shared["nat"]["create"]) and spec["region"] != shared["region"]:
            errors.append(f"region: {spec['region']} is not the shared services region {shared['region']}: the "
                          f"one NAT and the shared services subnet are there, and a cluster elsewhere would have "
                          f"no way out")
        if cidr is not None:
            rng = _network(snet.get("range")) if "range" in snet else None
            if rng is not None and not cidr.subnet_of(rng):
                errors.append(f"network.cidr {cidr} is not inside the network's range {rng} "
                              f"({SHARED_DIR}/{SHARED_STEM}.json, network.range)")
            own = _network(snet.get("cidr")) if made else None
            if own is not None and cidr.overlaps(own):
                errors.append(f"network.cidr {cidr} overlaps the shared services subnet {own}")
    if cidr is not None:
        for fname, other in sorted((others or {}).items()):
            # Another file may be malformed: that is its own run's to report.
            net = other.get("network") if isinstance(other, dict) else None
            theirs = _network(net.get("cidr")) if isinstance(net, dict) else None
            if theirs is not None and cidr.overlaps(theirs):
                errors.append(f"network.cidr {cidr} overlaps {theirs} in environments/{fname}")
    return errors


def load_shared(a, required=True):
    """The validated shared services file, or exit with every problem listed.
    None when there is none and it is not required."""
    path = os.path.join(a.shared_dir, f"{SHARED_STEM}.json")
    if not os.path.exists(path):
        if not required:
            return None
        fail(f"No {a.shared_dir}/{SHARED_STEM}.json: the one network, its NAT, the resolver and the runner are "
             f"described there (copy {a.shared_dir}/examples/example.json)")
    shared = load_json(path, "Shared services file")
    errors = validate_shared(shared)
    if errors:
        for e in errors:
            print(f"::error::{a.shared_dir}/{SHARED_STEM}.json: {e}")
        sys.exit(1)
    return shared


def environment_files(environments_dir, but=None):
    """Every environments/<stem>.json that is an environment file (not the
    schema, not a record), but the one named: {file name: spec}."""
    out = {}
    for path in sorted(glob.glob(os.path.join(environments_dir, "*.json"))):
        fname = os.path.basename(path)
        if fname.endswith(".outputs.json") or fname.endswith(".schema.json") or fname == f"{but}.json":
            continue
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict):
            out[fname] = doc
    return out


def load_environment(a):
    """The validated file, or exit with every problem listed."""
    if not STEM_RE.match(a.environment):
        fail(f"Not an environment file name: {a.environment!r} (environments/<environment>.json: lower-case "
             f"letters, digits and '-')")
    rel = f"{a.environments_dir}/{a.environment}.json"
    spec = load_json(os.path.join(a.environments_dir, f"{a.environment}.json"), "Environment file")
    errors = validate(spec, shared=load_shared(a, required=False),
                      others=environment_files(a.environments_dir, but=a.environment))
    if errors:
        for e in errors:
            print(f"::error::{rel}: {e}")
        sys.exit(1)
    return spec


def load_outputs(a):
    path = os.path.join(a.environments_dir, f"{a.environment}.outputs.json")
    if not os.path.exists(path):
        return {}
    return load_json(path, "Environment record")


def cluster_files(clusters_dir):
    """Every clusters/<name>.json (not the .outputs.json records)."""
    out = {}
    for path in sorted(glob.glob(os.path.join(clusters_dir, "*.json"))):
        if path.endswith(".outputs.json"):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict):
            out[os.path.basename(path)] = doc
    return out


# ------------------------------------------------------------------ tfvars
def shared_tfvars(shared, runtime):
    """What terraform/shared-services reads."""
    names = shared_network(shared)
    net, runner = shared["network"], shared["runner"]
    if runner["create"]:
        missing = [k for k in ("runner_image", "runner_service_account", "runner_scripts_dir") if not runtime.get(k)]
        if missing:
            fail(f"runner.create is true but there is no {', '.join(missing)}: the settings RUNNER_IMAGE and "
                 f"RUNNER_SERVICE_ACCOUNT (setup.sh with RUNNER_IMAGE and RUNNER=1 stores both) and the "
                 f"core-stack scripts the runner runs")
    le_create, le_schedule = lets_encrypt_switch(shared)
    if le_create:
        missing = [k for k in ("runner_image", "lets_encrypt_service_account", "state_bucket") if not runtime.get(k)]
        if missing:
            fail(f"lets_encrypt.create is true but there is no {', '.join(missing)}: setup.sh makes the job's "
                 f"service account and the state bucket and copies the runner image (the job runs in it), and "
                 f"stores all three in the settings")
    return {
        "shared": {
            "name": shared["name"],
            "project": shared["project"],
            "network_project": names["project"],
            "region": shared["region"],
            "lets_encrypt": {"create": le_create, "schedule": le_schedule},
            "network": {
                "create": net["create"],
                "network": names["network"],
                "subnetwork": names["subnetwork"],
                "cidr": net.get("cidr", "") if net["create"] else "",
            },
            "nat": {"create": shared["nat"]["create"]},
            "resolver": {"create": shared["resolver"]["create"]},
            "runner": {
                "create": runner["create"],
                "github_org": runner.get("github_org", ""),
                "labels": ",".join(runner.get("labels", RUNNER_LABELS)),
                "cpu": str(runner.get("cpu", "2")),
                "memory": runner.get("memory", "4Gi"),
                "app_secret": RUNNER_APP_SECRET,
            },
        },
        "runtime": {
            "cost_label_name": runtime.get("cost_label_name", ""),
            "cost_label_value": runtime.get("cost_label_value", ""),
            "runner_image": runtime.get("runner_image", ""),
            "runner_service_account": runtime.get("runner_service_account", ""),
            "runner_scripts_dir": runtime.get("runner_scripts_dir", ""),
            "lets_encrypt_service_account": runtime.get("lets_encrypt_service_account", ""),
            "state_bucket": runtime.get("state_bucket", ""),
        },
    }


def unit_tfvars(spec, unit, shared, runtime, stem=None):
    """What terraform/environment/dns reads. shared: the shared services
    file, or None when there is none. stem: the file's, for messages."""
    stem = stem or spec["name"]
    zones = zone_names(spec)
    private = spec["dns"]["private_zone"]["create"]
    # The private zone is attached to the one network: the shared services
    # file names it (the workflow has made it, or it exists already).
    if private and shared is None:
        fail(f"dns.private_zone.create is true in environments/{stem}.json, and there is no "
             f"{SHARED_DIR}/{SHARED_STEM}.json naming the network to attach the zone to")
    names = shared_network(shared) if shared is not None else {"project": "", "network": ""}
    env = {
        "name": spec["name"],
        "project": spec["project"],
        "dns_name": dns_name(spec),
        "public_zone": {"create": spec["dns"]["public_zone"]["create"],
                        "managed_zone": (zones["public"] or {}).get("managed_zone", "")},
        "private_zone": {"create": private,
                         "managed_zone": (zones["private"] or {}).get("managed_zone", "")},
        "network": names["network"] if private else "",
        "network_project": names["project"] if private else "",
    }
    return {"environment": env, "runtime": {
        "cost_label_name": runtime.get("cost_label_name", ""),
        "cost_label_value": runtime.get("cost_label_value", ""),
    }}


# ------------------------------------------------------------------- guard
def on_the_network(cluster, names):
    """Whether a cluster file is on the network the shared services file
    describes."""
    net = cluster.get("network") if isinstance(cluster.get("network"), dict) else {}
    return net.get("network") == names["network"] and (net.get("project") or cluster.get("project")) == names["project"]


def shared_dependents(shared, clusters, environment_records):
    """What in the repo still depends on the shared services network: reasons
    not to destroy it. environment_records: {file name: record}."""
    names = shared_network(shared)
    out = []
    for fname, c in clusters.items():
        if on_the_network(c, names):
            out.append(f"clusters/{fname} is on network {names['network']}")
    for fname, rec in sorted(environment_records.items()):
        zone = ((rec or {}).get("dns") or {}).get("private_zone") or {}
        if zone.get("created"):
            out.append(f"environments/{fname} still records the private zone {zone.get('managed_zone')}, attached "
                       f"to this network: run environment-dns with action destroy first")
    return out


def dependents(spec, unit, outputs, clusters, stem=None):
    """What in the repo still depends on an environment's zones: reasons not
    to destroy them."""
    zone = dns_name(spec)
    out = []
    for fname, c in clusters.items():
        if str(c.get("dns_zone", "")).rstrip(".") == zone:
            out.append(f"clusters/{fname} uses the zone {zone}")
    return out


def extra_records(record_sets, zone):
    """Of a zone's record sets (gcloud dns record-sets list --format json),
    those that are not the zone's own NS and SOA: what a destroy would lose."""
    apex = zone.rstrip(".") + "."
    out = []
    for r in record_sets or []:
        if r.get("type") in ("NS", "SOA") and r.get("name") == apex:
            continue
        out.append(f"{r.get('name')} {r.get('type')}")
    return out


# ------------------------------------------------------------------ record
def tf_value(outputs, key):
    v = outputs.get(key, {})
    return v.get("value") if isinstance(v, dict) and "value" in v else v


def shared_record(shared, tf, resolver_addresses=None):
    """shared-services/shared-services.outputs.json: what was made, by name."""
    names = shared_network(shared)
    net, runner = shared["network"], shared["runner"]
    rec = {
        "cloud": "gcp",
        "name": shared["name"],
        "project": shared["project"],
        "network_project": names["project"],
        "region": shared["region"],
        "network": {"created": net["create"], "network": names["network"], "subnetwork": names["subnetwork"]},
        "nat": {"created": shared["nat"]["create"]},
        "resolver": {"created": shared["resolver"]["create"]},
        "runner": {"created": runner["create"]},
        "lets_encrypt": {"created": lets_encrypt_switch(shared)[0]},
    }
    if rec["lets_encrypt"]["created"]:
        rec["lets_encrypt"]["job"] = tf_value(tf, "lets_encrypt_job")
        rec["lets_encrypt"]["schedule"] = lets_encrypt_switch(shared)[1]
    for k in ("range", "cidr"):
        if k in net:
            rec["network"][k] = net[k]
    if shared["nat"]["create"]:
        rec["nat"]["router"] = tf_value(tf, "nat_router")
    if shared["resolver"]["create"]:
        # Where a DNS server outside Google Cloud forwards the environments'
        # private zones: one address in each subnet of the network.
        rec["resolver"]["policy"] = tf_value(tf, "resolver_policy")
        rec["resolver"]["addresses"] = sorted(resolver_addresses or [])
    if runner["create"]:
        rec["runner"].update({"worker_pool": tf_value(tf, "runner_worker_pool"),
                              "github_org": runner["github_org"],
                              "labels": runner.get("labels", RUNNER_LABELS)})
    return rec


def unit_record(spec, unit, tf):
    """The dns section of environments/<env>.outputs.json."""
    zones = zone_names(spec)
    rec = {"dns_zone": dns_name(spec)}
    for kind in ("public", "private"):
        z = zones[kind]
        if z is None:
            rec[f"{kind}_zone"] = None
            continue
        entry = {"created": spec["dns"][f"{kind}_zone"]["create"], **z}
        if kind == "public" and entry["created"]:
            entry["name_servers"] = tf_value(tf, "public_name_servers") or []
        rec[f"{kind}_zone"] = entry
    return rec


def merge_record(spec, existing, unit, section):
    """The whole record with one unit's section replaced (None: taken out)."""
    doc = dict(existing or {})
    # An older record may hold a network section: an environment makes no
    # network of its own any more.
    doc.pop("network", None)
    doc.update({"cloud": "gcp", "name": spec["name"], "project": spec["project"], "region": spec["region"]})
    if section is None:
        doc.pop(unit, None)
    else:
        doc[unit] = section
    return doc


# ------------------------------------------------------------ cluster file
def taken_ranges(clusters):
    """Every range a cluster file holds for itself: [(file name, network)]."""
    out = []
    for fname, c in sorted(clusters.items()):
        for r in create_cluster.cluster_ranges(c):
            out.append((fname, r))
    return out


def next_block(cidr, taken, wanted=None):
    """The cluster's block of the environment's range: the one asked for, or
    the first /19 no cluster file holds any part of."""
    cidr = ipaddress.ip_network(cidr)
    if wanted:
        block = _network(wanted)
        if block is None or block.prefixlen != BLOCK_PREFIX or not block.subnet_of(cidr):
            fail(f"block {wanted!r} is not a /{BLOCK_PREFIX} inside the environment's range {cidr}")
        held = sorted({f for f, r in taken if r.overlaps(block)})
        if held:
            fail(f"block {block} is taken: it overlaps the ranges of {', '.join('clusters/' + f for f in held)}")
        return block
    for block in cidr.subnets(new_prefix=BLOCK_PREFIX):
        if not any(r.overlaps(block) for _, r in taken):
            return block
    fail(f"The environment's range {cidr} has no free /{BLOCK_PREFIX} left: every block is held by a cluster "
         f"file. Give the environment a larger range (network.cidr), or remove a cluster file that is not in use")


def block_ranges(block):
    """A block's two ranges: the nodes' subnet and the pods' secondary range."""
    block = ipaddress.ip_network(block)
    nodes = next(block.subnets(new_prefix=NODES_PREFIX))
    pods = list(block.subnets(new_prefix=PODS_PREFIX))[-1]
    return nodes, pods


def block_services(block):
    """A block's Services range: its second /22, next to the nodes' subnet
    and below the pods' half. A range of the cluster's own, so the create does
    not depend on GKE's managed Services range being offered on the network
    (unconfirmed for a Shared VPC)."""
    block = ipaddress.ip_network(block)
    return list(block.subnets(new_prefix=SERVICES_PREFIX))[1]


def cluster_spec(spec, shared, a, clusters, stem=None):
    """clusters/<cluster>.json for a new cluster of this environment."""
    stem = stem or spec["name"]
    cidr = (spec.get("network") or {}).get("cidr")
    if not cidr:
        fail(f"environments/{stem}.json has no network.cidr, so there is no range to take a block from. Give it "
             f"one (e.g. 10.81.0.0/16), or write clusters/{a.cluster}.json by hand, naming a subnet and a pods "
             f"range that exist (clusters/examples/example-gce-dev-gke1.json)")
    names = shared_network(shared)
    block = next_block(cidr, taken_ranges(clusters), a.block)
    nodes, pods = block_ranges(block)
    return {
        "name": a.cluster,
        "project": spec["project"],
        "location": a.location or spec["region"],
        "zone_prefix": spec["name"],
        "dns_zone": dns_name(spec),
        # Where the create grants external-dns its role: the project of the
        # zone it writes (the private one; else the public one).
        "dns_project": dns_project(spec),
        "kubernetes_version": a.kubernetes_version,
        "network": {
            # The create makes the cluster's subnet and its pods range on
            # this block (terraform/create-cluster/0-network).
            "create": True,
            "project": names["project"],
            "network": names["network"],
            "subnetwork": a.cluster,
            "pods_range": f"{a.cluster}-pods",
            "block": str(block),
            "nodes_cidr": str(nodes),
            "pods_cidr": str(pods),
            # Services on a range of the cluster's own (<cluster>-services).
            # Take the key out, before the first create, for GKE's managed
            # range instead.
            "services_cidr": str(block_services(block)),
        },
        "node_pools": {
            "system": {"machine_type": a.system_machine_type, "count": a.node_count, "disk_size": 100},
            "general": {"machine_type": a.general_machine_type, "count": a.node_count, "disk_size": 150},
        },
        # When GKE may upgrade the cluster by itself (UTC): the defaults,
        # written out to be changed.
        "maintenance": {k: (list(v) if isinstance(v, list) else v)
                        for k, v in create_cluster.MAINTENANCE_DEFAULTS.items()},
        "global_namespaces": ["argocd", "monitoring"],
    }


# ----------------------------------------------------------- Let's Encrypt
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def lets_encrypt_tfvars(spec, outputs, email, staging, secrets_project, renew_now=False, runtime=None, stem=None):
    """What terraform/lets-encrypt reads: the environment's public zone, as
    environment-dns.yml recorded it (made there, or the existing one named)."""
    runtime = runtime or {}
    stem = stem or spec["name"]
    if not EMAIL_RE.match(email or ""):
        fail("The setting LETS_ENCRYPT_EMAIL is not set to an address: Let's Encrypt requires a "
             "registration contact (bash scripts/settings.sh write --project <shared services project> "
             "--set LETS_ENCRYPT_EMAIL=<address>)")
    if not PROJECT_RE.match(secrets_project or ""):
        fail("The setting SECRETS_PROJECT is not set: the zone certificate is stored in the shared "
             "services project's Secret Manager")
    dns = outputs.get("dns") or {}
    public = dns.get("public_zone") or {}
    if not public.get("managed_zone"):
        fail(f"environments/{stem}.outputs.json records no public zone: run environment-dns (action apply) "
             f"first. Let's Encrypt validates through the public zone (DNS-01); with dns.public_zone.create false "
             f"the file must name the existing one (managed_zone)")
    doc = {
        "acme_email": email,
        "acme_use_staging": bool(staging),
        "secrets_project": secrets_project,
        "cost_label_name": runtime.get("cost_label_name", ""),
        "cost_label_value": runtime.get("cost_label_value", ""),
        # Keyed on the prefix, as on AWS and Azure: it names the secret.
        "hosted_zones": {
            spec["name"]: {
                "dns_zone_prefix": spec["name"],
                "public_dns_zone": dns_name(spec),
                "project": public.get("project") or spec["project"],
                "managed_zone": public["managed_zone"],
            },
        },
    }
    if renew_now:
        # Longer than any certificate lasts: reissue whatever is left.
        doc["min_days_remaining"] = 365
    return doc


def cert_secret_name(spec):
    """gkemanagerzones-<prefix>-dns-zone-certs: what core-stack reads on
    Google Cloud (as /EKSManagerZones/gkemanagerzones-<prefix>-dns-zone-certs on AWS)."""
    return f"gkemanagerzones-{spec['name']}-dns-zone-certs"


# ---------------------------------------------------------------- commands
def _how(created, existing):
    return "create" if created else (f"existing {existing}" if existing else "none")


def cmd_shared_validate(a):
    shared = load_shared(a)
    names = shared_network(shared)
    net = shared["network"]
    print(f"{shared['name']}: shared services project {shared['project']}, network project {names['project']}, "
          f"region {shared['region']}")
    print(f"  network       {_how(net['create'], names['network'])}" + (f", range {net['range']}" if "range" in net else ""))
    print(f"  subnet        {names['subnetwork']}" + (f" {net['cidr']}" if net["create"] else ""))
    for k in ("nat", "resolver", "runner"):
        print(f"  {k:13} {_how(shared[k]['create'], None)}")
    job, schedule = lets_encrypt_switch(shared)
    print(f"  {'lets_encrypt':13} {_how(job, None)}" + (f", every {schedule} (UTC)" if job else ""))
    # Every environment file must agree with it: found here, before anything
    # is made.
    bad = 0
    files = environment_files(a.environments_dir)
    for fname, spec in files.items():
        others = {f: s for f, s in files.items() if f != fname}
        for e in validate(spec, shared=shared, others=others):
            print(f"::error::{a.environments_dir}/{fname}: {e}")
            bad += 1
    if bad:
        sys.exit(1)
    gh_output(project=shared["project"], network_project=names["project"], region=shared["region"],
              network=names["network"], subnetwork=names["subnetwork"],
              resolver=str(shared["resolver"]["create"]).lower(),
              runner=str(shared["runner"]["create"]).lower(),
              lets_encrypt=str(lets_encrypt_switch(shared)[0]).lower())


def cmd_shared_tfvars(a):
    shared = load_shared(a)
    doc = shared_tfvars(shared, json.loads(a.runtime))
    path = os.path.join(a.out, "shared-services.auto.tfvars.json")
    write_json(path, doc)
    names = shared_network(shared)
    gh_output(project=shared["project"], network_project=names["project"], region=shared["region"],
              network=names["network"], tfvars=path)
    print(f"Wrote {path}")


def environment_records(environments_dir):
    out = {}
    for path in sorted(glob.glob(os.path.join(environments_dir, "*.outputs.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                out[os.path.basename(path)] = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
    return out


def cmd_shared_guard(a):
    shared = load_shared(a)
    found = shared_dependents(shared, cluster_files(a.clusters_dir), environment_records(a.environments_dir))
    if not found:
        print("Nothing in the repo depends on the shared services network.")
        return
    level = "warning" if a.force else "error"
    for d in found:
        print(f"::{level}::{d}")
    if a.force:
        print("force is set: destroying shared services anyway.")
        return
    fail(f"Refused: {len(found)} thing(s) still depend on the shared services network (above). "
         f"Remove them first, or run again with force.")


def cmd_shared_record(a):
    shared = load_shared(a)
    path = os.path.join(a.shared_dir, f"{SHARED_STEM}.outputs.json")
    if a.destroyed:
        if os.path.exists(path):
            os.remove(path)
        print(f"Removed {path}: nothing of shared services is recorded any more")
        return
    addresses = []
    if a.resolver_addresses:
        # gcloud compute addresses list --format json, purpose DNS_RESOLVER.
        for item in load_json(a.resolver_addresses, "Resolver addresses") or []:
            if isinstance(item, dict) and item.get("address"):
                addresses.append(item["address"])
    write_json(path, shared_record(shared, load_json(a.terraform_outputs, "Terraform outputs"), addresses))
    print(f"Wrote {path}")


def cmd_validate(a):
    spec = load_environment(a)
    zones = zone_names(spec)
    cidr = (spec.get("network") or {}).get("cidr")
    print(f"{spec['name']}: project {spec['project']}, region {spec['region']}, zone {dns_name(spec)}")
    print(f"  range         {cidr or 'none (its clusters name subnets that exist)'}")
    for kind in ("public", "private"):
        print(f"  {kind + ' zone':13} {_how(spec['dns'][kind + '_zone']['create'], zones[kind] and zones[kind]['managed_zone'])}")
    gh_output(project=spec["project"], region=spec["region"], dns_name=dns_name(spec))


def cmd_tfvars(a):
    spec = load_environment(a)
    doc = unit_tfvars(spec, a.unit, load_shared(a, required=False), json.loads(a.runtime), stem=a.environment)
    path = os.path.join(a.out, f"{a.unit}.auto.tfvars.json")
    write_json(path, doc)
    zones = zone_names(spec)
    gh_output(project=spec["project"], region=spec["region"], dns_name=dns_name(spec), tfvars=path,
              public_zone=(zones["public"] or {}).get("managed_zone", ""),
              public_zone_project=(zones["public"] or {}).get("project", ""),
              public_zone_created=str(spec["dns"]["public_zone"]["create"]).lower(),
              private_zone=(zones["private"] or {}).get("managed_zone", ""),
              private_zone_created=str(spec["dns"]["private_zone"]["create"]).lower())
    print(f"Wrote {path}")


def cmd_guard(a):
    spec = load_environment(a)
    found = dependents(spec, a.unit, load_outputs(a), cluster_files(a.clusters_dir), stem=a.environment)
    for path in a.record_sets or []:
        found += [f"the zone still has the record {r}" for r in extra_records(load_json(path, "Record sets"), dns_name(spec))]
    if not found:
        print(f"Nothing in the repo depends on {spec['name']}'s {a.unit}.")
        return
    level = "warning" if a.force else "error"
    for d in found:
        print(f"::{level}::{d}")
    if a.force:
        print(f"force is set: destroying {spec['name']}'s {a.unit} anyway.")
        return
    fail(f"Refused: {len(found)} thing(s) still depend on {spec['name']}'s {a.unit} (above). "
         f"Remove them first, or run again with force.")


def cmd_records(a):
    """The record sets a forced destroy deletes first: name, tab, type."""
    spec = load_environment(a)
    for r in extra_records(load_json(a.record_sets, "Record sets"), dns_name(spec)):
        print("\t".join(r.split(" ")))


def cmd_record(a):
    spec = load_environment(a)
    section = None if a.destroyed else unit_record(spec, a.unit, load_json(a.terraform_outputs, "Terraform outputs"))
    doc = merge_record(spec, load_outputs(a), a.unit, section)
    path = os.path.join(a.environments_dir, f"{a.environment}.outputs.json")
    if not any(u in doc for u in UNITS):
        # Nothing of the environment is left: no record either.
        if os.path.exists(path):
            os.remove(path)
        print(f"Removed {path}: nothing of {spec['name']} is recorded any more")
        return
    write_json(path, doc)
    print(f"Wrote {path}")


def cmd_cluster_file(a):
    spec = load_environment(a)
    path = os.path.join(a.clusters_dir, f"{a.cluster}.json")
    if os.path.exists(path):
        fail(f"{a.clusters_dir}/{a.cluster}.json exists already: it is yours to edit, and is never overwritten here")
    cluster = cluster_spec(spec, load_shared(a), a, cluster_files(a.clusters_dir), stem=a.environment)
    errors = create_cluster.validate(cluster)
    if errors:
        for e in errors:
            print(f"::error::{a.clusters_dir}/{a.cluster}.json: {e}")
        sys.exit(1)
    write_json(path, cluster)
    net = cluster["network"]
    gh_output(block=net["block"], nodes_cidr=net["nodes_cidr"], pods_cidr=net["pods_cidr"])
    print(f"Wrote {path}: block {net['block']} of {spec['name']}'s range (nodes {net['nodes_cidr']}, "
          f"pods {net['pods_cidr']}), Kubernetes {cluster['kubernetes_version']}")


def cmd_lets_encrypt_tfvars(a):
    spec = load_environment(a)
    doc = lets_encrypt_tfvars(spec, load_outputs(a), a.email, a.staging == "true", a.secrets_project,
                              renew_now=a.renew_now, runtime=json.loads(a.runtime), stem=a.environment)
    path = os.path.join(a.out, "lets-encrypt.auto.tfvars.json")
    write_json(path, doc)
    zone = doc["hosted_zones"][spec["name"]]
    gh_output(tfvars=path, secret=cert_secret_name(spec), dns_name=zone["public_dns_zone"],
              zone_project=zone["project"], managed_zone=zone["managed_zone"])
    print(f"Wrote {path}: *.{zone['public_dns_zone']} -> {cert_secret_name(spec)} in {a.secrets_project}"
          f"{' (STAGING: an untrusted root)' if doc['acme_use_staging'] else ''}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def dirs(s):
        s.add_argument("--environments-dir", default="environments")
        s.add_argument("--clusters-dir", default="clusters")
        s.add_argument("--shared-dir", default=SHARED_DIR)

    def shared_command(name, fn):
        s = sub.add_parser(name)
        dirs(s)
        s.set_defaults(fn=fn)
        return s

    def command(name, fn, unit=False):
        s = sub.add_parser(name)
        s.add_argument("--environment", required=True)
        dirs(s)
        if unit:
            s.add_argument("--unit", required=True, choices=UNITS)
        s.set_defaults(fn=fn)
        return s

    shared_command("shared-validate", cmd_shared_validate)
    s = shared_command("shared-tfvars", cmd_shared_tfvars)
    s.add_argument("--runtime", default="{}", help="JSON object of values from the workflow")
    s.add_argument("--out", default="build/environment")
    s = shared_command("shared-guard", cmd_shared_guard)
    s.add_argument("--force", action="store_true")
    s = shared_command("shared-record", cmd_shared_record)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--terraform-outputs")
    g.add_argument("--destroyed", action="store_true")
    s.add_argument("--resolver-addresses",
                   help="the network's inbound DNS addresses (gcloud compute addresses list --format json)")

    command("validate", cmd_validate)
    s = command("tfvars", cmd_tfvars, unit=True)
    s.add_argument("--runtime", default="{}", help="JSON object of values from the workflow")
    s.add_argument("--out", default="build/environment")
    s.add_argument("--destroy", action="store_true", help="the variables for a destroy (the same ones)")
    s = command("guard", cmd_guard, unit=True)
    s.add_argument("--force", action="store_true")
    s.add_argument("--record-sets", action="append",
                   help="a zone's record sets (gcloud dns record-sets list --format json); repeatable")
    s = command("records", cmd_records)
    s.add_argument("--record-sets", required=True)
    s = command("record", cmd_record, unit=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--terraform-outputs")
    g.add_argument("--destroyed", action="store_true")
    s = command("cluster-file", cmd_cluster_file)
    s.add_argument("--cluster", required=True)
    s.add_argument("--kubernetes-version", required=True)
    s.add_argument("--location", default="", help="a region or a zone; default the environment's region")
    s.add_argument("--block", default="",
                   help="the cluster's /19 of the environment's range; default the next free one")
    s.add_argument("--system-machine-type", default="e2-standard-4")
    s.add_argument("--general-machine-type", default="e2-standard-8")
    s.add_argument("--node-count", type=int, default=1)
    s = command("lets-encrypt-tfvars", cmd_lets_encrypt_tfvars)
    s.add_argument("--email", required=True)
    s.add_argument("--staging", required=True, choices=("true", "false"))
    s.add_argument("--secrets-project", required=True)
    s.add_argument("--renew-now", action="store_true",
                   help="reissue whatever the days remaining (a staging certificate being replaced)")
    s.add_argument("--runtime", default="{}", help="JSON object of values from the workflow")
    s.add_argument("--out", default="build/environment")
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
