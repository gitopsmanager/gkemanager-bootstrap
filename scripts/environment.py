#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Steps of the environment workflows (environment-network.yml, environment-dns.yml,
environment-cluster-file.yml) that are not Terraform.

    validate      check environments/<env>.json, dependencies included, before
                  anything is created
    tfvars        validate, then write the variables one unit reads
                  (build/environment/<unit>.auto.tfvars.json)
    guard         before a destroy: refuse when something still depends on the
                  unit (a clusters/*.json on the network or the zone, DNS still
                  recorded on the network, records left in a zone)
    records       list a zone's record sets other than its own NS and SOA
                  (what a forced destroy deletes first)
    record        write the unit's section of environments/<env>.outputs.json
                  from Terraform's outputs, or take it out after a destroy
    cluster-file  write clusters/<cluster>.json from the environment's recorded
                  outputs and a few inputs; checked with the create's own
                  validation (scripts/create_cluster.py)
    lets-encrypt-tfvars
                  the variables terraform/lets-encrypt reads for the
                  environment's public zone (lets-encrypt.yml)

An environment is one file: the network, its NAT and the two Cloud DNS zones
(<name>.gcp.<domain>, public and private) that the clusters of that environment
share. Every piece has `create`: true makes it here, false names the existing
one instead (or none). --environment is the file's stem (environments/<stem>.json),
which also keys the state and the record; `name` inside the file names the
resources and the zone, and need not be the stem. Standard library only.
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
# (<name>-dns-zone-certs) and prefixes every resource made here: short.
NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,18}[a-z0-9])?$")
# The file's stem: the workflows' `environment` input, the state key and the
# record's name.
STEM_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")
DOMAIN_RE = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
PROJECT_RE = create_cluster.PROJECT_RE
REGION_RE = re.compile(r"^[a-z]+-[a-z]+[0-9]$")
RESOURCE_RE = create_cluster.RESOURCE_RE

SPEC_KEYS = {"name", "domain", "project", "region", "network", "nat", "dns"}
NETWORK_CREATE_KEYS = {"create", "cidr"}
NETWORK_EXISTING_KEYS = {"create", "network", "subnetwork", "pods_range", "services_range"}
NETWORK_NAMES = ("network", "subnetwork", "pods_range", "services_range")
NAT_KEYS = {"create"}
DNS_KEYS = {"public_zone", "private_zone"}
ZONE_CREATE_KEYS = {"create"}
ZONE_EXISTING_KEYS = {"create", "managed_zone", "project"}

UNITS = ("network", "dns")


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


def network_names(spec):
    """The network the environment's clusters use: the one made here (named
    after the environment) or the existing one the file names. None when the
    file names no network at all."""
    net = spec["network"]
    if net["create"]:
        n = spec["name"]
        return {"network": f"{n}-vpc", "subnetwork": f"{n}-gke",
                "pods_range": f"{n}-gke-pods", "services_range": f"{n}-gke-services"}
    if all(net.get(k) for k in NETWORK_NAMES):
        return {k: net[k] for k in NETWORK_NAMES}
    return None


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


def validate(spec):
    """Every problem in the file, dependencies between the pieces included.
    An empty list means it is safe to start."""
    errors = []
    if not isinstance(spec, dict):
        return ["must be a JSON object"]
    extra = set(spec) - SPEC_KEYS
    if extra:
        errors.append(f"unknown keys {sorted(extra)}")
    for k in sorted(SPEC_KEYS - set(spec)):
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

    # ---- the pieces, each on its own
    net, nat, dns = spec["network"], spec["nat"], spec["dns"]
    shapes_ok = True
    if not _is_bool(net, "create"):
        errors.append("network: an object with create true or false")
        shapes_ok = False
    elif net["create"]:
        extra = set(net) - NETWORK_CREATE_KEYS
        if extra:
            errors.append(f"network: unknown keys {sorted(extra)} (with create true only cidr is read; "
                          "the names are for an existing network, with create false)")
        try:
            cidr = ipaddress.ip_network(str(net.get("cidr", "")))
            if cidr.version != 4 or not cidr.is_private:
                errors.append("network.cidr: a private IPv4 range, e.g. 10.20.0.0/16")
            elif not 8 <= cidr.prefixlen <= 20:
                errors.append("network.cidr: between a /8 and a /20 (nodes, pods and services are carved from it)")
        except ValueError:
            errors.append("network.cidr: required with create true: a private IPv4 range, e.g. 10.20.0.0/16")
    else:
        extra = set(net) - NETWORK_EXISTING_KEYS
        if extra:
            errors.append(f"network: unknown keys {sorted(extra)} (with create false: network, subnetwork, "
                          "pods_range, services_range, the existing ones)")
        named = [k for k in NETWORK_NAMES if k in net]
        if named and len(named) != len(NETWORK_NAMES):
            errors.append("network: with create false name all four of network, subnetwork, pods_range and "
                          "services_range (the existing VPC, its subnet in the region and the subnet's two "
                          "secondary ranges), or none of them")
        for k in named:
            if not RESOURCE_RE.match(str(net[k])):
                errors.append(f"network.{k}: a Google Cloud resource name")

    if not _is_bool(nat, "create"):
        errors.append("nat: an object with create true or false")
        shapes_ok = False
    elif set(nat) - NAT_KEYS:
        errors.append(f"nat: unknown keys {sorted(set(nat) - NAT_KEYS)}")

    if not isinstance(dns, dict) or set(dns) != DNS_KEYS:
        errors.append("dns: an object with public_zone and private_zone")
        shapes_ok = False
    else:
        for kind in ("public_zone", "private_zone"):
            z = dns[kind]
            if not _is_bool(z, "create"):
                errors.append(f"dns.{kind}: an object with create true or false")
                shapes_ok = False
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
    if not shapes_ok or errors:
        return errors

    # ---- dependencies between them
    has_network = network_names(spec) is not None
    if nat["create"] and not has_network:
        errors.append("nat.create is true but there is no network: set network.create true, or name the "
                      "existing network (network, subnetwork, pods_range, services_range), or set nat.create false")
    if dns["private_zone"]["create"] and not has_network:
        errors.append("dns.private_zone.create is true but there is no network to attach the zone to: set "
                      "network.create true, or name the existing network, or set dns.private_zone.create false")
    return errors


def load_environment(a):
    """The validated file, or exit with every problem listed."""
    if not STEM_RE.match(a.environment):
        fail(f"Not an environment file name: {a.environment!r} (environments/<environment>.json: lower-case "
             f"letters, digits and '-')")
    rel = f"{a.environments_dir}/{a.environment}.json"
    spec = load_json(os.path.join(a.environments_dir, f"{a.environment}.json"), "Environment file")
    errors = validate(spec)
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
def unit_tfvars(spec, unit, outputs, runtime, destroy=False, stem=None):
    """What terraform/environment/<unit> reads. stem: the file's, for messages."""
    stem = stem or spec["name"]
    names = network_names(spec)
    if unit == "network":
        net = spec["network"]
        env = {
            "name": spec["name"],
            "project": spec["project"],
            "region": spec["region"],
            "network": {
                "create": net["create"],
                "cidr": net.get("cidr", "") if net["create"] else "",
                **(names or {k: "" for k in NETWORK_NAMES}),
            },
            "nat": {"create": spec["nat"]["create"]},
        }
    else:
        zones = zone_names(spec)
        private = spec["dns"]["private_zone"]["create"]
        # A network made here must exist before a zone is attached to it (a
        # destroy only needs its name).
        if private and spec["network"]["create"] and not destroy and not (outputs.get("network") or {}).get("network"):
            fail(f"dns.private_zone.create is true and the network is made here, but "
                 f"environments/{stem}.outputs.json records no network yet: run environment-network "
                 f"(action apply) first")
        env = {
            "name": spec["name"],
            "project": spec["project"],
            "dns_name": dns_name(spec),
            "public_zone": {"create": spec["dns"]["public_zone"]["create"],
                            "managed_zone": (zones["public"] or {}).get("managed_zone", "")},
            "private_zone": {"create": private,
                             "managed_zone": (zones["private"] or {}).get("managed_zone", "")},
            "network": names["network"] if (private and names) else "",
        }
    return {"environment": env, "runtime": {
        "cost_label_name": runtime.get("cost_label_name", ""),
        "cost_label_value": runtime.get("cost_label_value", ""),
    }}


# ------------------------------------------------------------------- guard
def dependents(spec, unit, outputs, clusters, stem=None):
    """What in the repo still depends on a unit: reasons not to destroy it."""
    stem = stem or spec["name"]
    out = []
    if unit == "network":
        names = network_names(spec)
        for fname, c in clusters.items():
            net = c.get("network") if isinstance(c.get("network"), dict) else {}
            if names and c.get("project") == spec["project"] and net.get("network") == names["network"]:
                out.append(f"clusters/{fname} is on network {names['network']}")
        dns = outputs.get("dns") or {}
        if (dns.get("private_zone") or {}).get("created"):
            out.append(f"environments/{stem}.outputs.json still records the private zone "
                       f"{dns['private_zone'].get('managed_zone')}, attached to this network: "
                       f"run environment-dns with action destroy first")
    else:
        zone = dns_name(spec)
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


def unit_record(spec, unit, tf):
    """A unit's section of environments/<env>.outputs.json."""
    if unit == "network":
        names = network_names(spec)
        rec = {"created": spec["network"]["create"]}
        rec.update(names or {})
        rec["nat"] = spec["nat"]["create"]
        if spec["network"]["create"]:
            rec["cidr"] = spec["network"]["cidr"]
            for k in ("nodes_cidr", "pods_cidr", "services_cidr"):
                rec[k] = tf_value(tf, k)
        if spec["nat"]["create"]:
            rec["nat_router"] = tf_value(tf, "nat_router")
        return rec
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
    doc.update({"cloud": "gcp", "name": spec["name"], "project": spec["project"], "region": spec["region"]})
    if section is None:
        doc.pop(unit, None)
    else:
        doc[unit] = section
    return doc


# ------------------------------------------------------------ cluster file
def cluster_spec(spec, outputs, a, stem=None):
    """clusters/<cluster>.json for a cluster in this environment."""
    stem = stem or spec["name"]
    net = outputs.get("network") or {}
    if not all(net.get(k) for k in NETWORK_NAMES):
        fail(f"environments/{stem}.outputs.json records no network: run environment-network "
             f"(action apply) first. With network.create false it records the existing network the file names; "
             f"an environment that names no network cannot have a cluster file written for it")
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
            **{k: net[k] for k in NETWORK_NAMES},
            "master_cidr": a.master_cidr,
        },
        "node_pools": {
            "system": {"machine_type": a.system_machine_type, "count": a.node_count, "disk_size": 100},
            "general": {"machine_type": a.general_machine_type, "count": a.node_count, "disk_size": 150},
        },
        "global_namespaces": ["argocd", "monitoring"],
    }


def master_cidr_clashes(cluster, clusters):
    """Other cluster files on the same network whose control plane range
    overlaps this one's."""
    try:
        mine = ipaddress.ip_network(cluster["network"]["master_cidr"])
    except ValueError:
        return []
    out = []
    for fname, c in clusters.items():
        net = c.get("network") if isinstance(c.get("network"), dict) else {}
        if c.get("project") != cluster["project"] or net.get("network") != cluster["network"]["network"]:
            continue
        try:
            if ipaddress.ip_network(net.get("master_cidr", "")).overlaps(mine):
                out.append(f"clusters/{fname} ({net['master_cidr']})")
        except ValueError:
            continue
    return out


# ----------------------------------------------------------- Let's Encrypt
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def lets_encrypt_tfvars(spec, outputs, email, staging, secrets_project, renew_now=False, runtime=None, stem=None):
    """What terraform/lets-encrypt reads: the environment's public zone, as
    environment-dns.yml recorded it (made there, or the existing one named)."""
    runtime = runtime or {}
    stem = stem or spec["name"]
    if not EMAIL_RE.match(email or ""):
        fail("The repository variable LETS_ENCRYPT_EMAIL is not set to an address: Let's Encrypt requires a "
             "registration contact")
    if not PROJECT_RE.match(secrets_project or ""):
        fail("The repository variable SECRETS_PROJECT is not set: the zone certificate is stored in the shared "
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
    """<prefix>-dns-zone-certs: what core-stack reads on Google Cloud."""
    return f"{spec['name']}-dns-zone-certs"


# ---------------------------------------------------------------- commands
def cmd_validate(a):
    spec = load_environment(a)
    names, zones = network_names(spec), zone_names(spec)

    def how(created, existing):
        return "create" if created else (f"existing {existing}" if existing else "none")

    print(f"{spec['name']}: project {spec['project']}, region {spec['region']}, zone {dns_name(spec)}")
    print(f"  network       {how(spec['network']['create'], names and names['network'])}")
    print(f"  nat           {how(spec['nat']['create'], None)}")
    for kind in ("public", "private"):
        print(f"  {kind + ' zone':13} {how(spec['dns'][kind + '_zone']['create'], zones[kind] and zones[kind]['managed_zone'])}")
    gh_output(project=spec["project"], region=spec["region"], dns_name=dns_name(spec))


def cmd_tfvars(a):
    spec = load_environment(a)
    doc = unit_tfvars(spec, a.unit, load_outputs(a), json.loads(a.runtime), destroy=a.destroy, stem=a.environment)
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
    cluster = cluster_spec(spec, load_outputs(a), a, stem=a.environment)
    errors = create_cluster.validate(cluster)
    clashes = master_cidr_clashes(cluster, cluster_files(a.clusters_dir))
    if clashes:
        errors.append(f"master_cidr {a.master_cidr} overlaps another cluster's on the same network: "
                      f"{', '.join(clashes)}. Give this one another /28")
    if errors:
        for e in errors:
            print(f"::error::{a.clusters_dir}/{a.cluster}.json: {e}")
        sys.exit(1)
    write_json(path, cluster)
    print(f"Wrote {path}")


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

    def command(name, fn, unit=False):
        s = sub.add_parser(name)
        s.add_argument("--environment", required=True)
        s.add_argument("--environments-dir", default="environments")
        s.add_argument("--clusters-dir", default="clusters")
        if unit:
            s.add_argument("--unit", required=True, choices=UNITS)
        s.set_defaults(fn=fn)
        return s

    command("validate", cmd_validate)
    s = command("tfvars", cmd_tfvars, unit=True)
    s.add_argument("--runtime", default="{}", help="JSON object of values from the workflow")
    s.add_argument("--out", default="build/environment")
    s.add_argument("--destroy", action="store_true", help="the variables for a destroy")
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
    s.add_argument("--master-cidr", default="172.16.0.0/28")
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
