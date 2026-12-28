#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""
Steps of bootstrap-destroy-cluster.yml (GKE) that are not Terraform: working
out, from what kubectl and gcloud list, what a destroy removes before and
after the cluster itself. It only reads and prints; the workflow's steps and
scripts/destroy-cluster-kubernetes.sh do the deleting.

    plan            from the cluster's Services, volume claims and volumes
                    (kubectl get ... -o json): the load balancer Services and
                    the namespaces that go first, and which disks are deleted
                    and which are kept. Writes the plan as JSON and prints it
    list            one list of a plan, a line each (for a shell loop)
    remaining       what of a plan is still there, from a fresh look at the
                    cluster; exit 1 while anything is
    zones           the managed zones (gcloud dns managed-zones list
                    --format json) that serve the cluster's DNS zone
    owned-records   of a zone's record sets (gcloud dns record-sets list
                    --format json), those external-dns on this cluster made:
                    name, tab, type

What goes before the cluster, and why:

  load balancers   A Service of type LoadBalancer is deleted, and its load
                   balancer with it: the controller that made it removes it
                   before the Service goes. A cluster deleted with the Service
                   still in it may leave the load balancer behind.
  volume claims    A claim's disk is deleted with the claim when its volume's
                   reclaim policy is Delete. A claim comes back while what
                   uses it is running (a StatefulSet, or the operator that
                   owns one, makes it again), so the claim's whole namespace
                   is deleted: nothing can be made in a namespace that is
                   going. kube-system, kube-public, kube-node-lease and
                   default are never deleted; a claim in one of them is
                   deleted by itself.
  retained disks   A volume whose reclaim policy is Retain (the class
                   default-retain, which the Elasticsearch volumes ask for)
                   keeps its disk when its claim goes, and when the cluster
                   goes. That is what Retain is for, so they are kept and
                   listed, with the command that deletes each, unless the run
                   asks for them to go (delete_retained_disks): each such
                   volume's policy is then set to Delete first.

Standard library only.
"""
import argparse
import json
import re
import sys

PROTECTED_NAMESPACES = ("default", "kube-node-lease", "kube-public", "kube-system")
PD_DRIVER = "pd.csi.storage.gke.io"
DISK_RE = re.compile(r"^projects/([^/]+)/(zones|regions)/([^/]+)/disks/([^/]+)$")
# The record types external-dns writes an ownership record for, as the first
# label of that record's name: "a-<name>", "cname-<name>".
OWNED_TYPES = ("a", "aaaa", "cname", "ns", "mx", "srv", "txt", "naptr")
# What an ownership record with the name of the record itself (the older
# format) stands for.
SAME_NAME_TYPES = ("A", "AAAA", "CNAME")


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


def items(doc):
    """A kubectl list's items."""
    return (doc or {}).get("items") or []


def _key(obj):
    meta = obj.get("metadata") or {}
    return f"{meta.get('namespace')}/{meta.get('name')}"


# ------------------------------------------------------------------ cluster
def load_balancers(services):
    """The Services of type LoadBalancer, as namespace/name."""
    return sorted(_key(s) for s in items(services) if (s.get("spec") or {}).get("type") == "LoadBalancer")


def claims(pvcs):
    """Every volume claim, as namespace/name."""
    return sorted(_key(c) for c in items(pvcs))


def disk_of(pv):
    """A volume's Google Cloud disk (projects/<project>/zones/<zone>/disks/<name>,
    or regions/ for a regional disk), or nothing when it is not one."""
    spec = pv.get("spec") or {}
    csi = spec.get("csi") or {}
    if csi.get("driver") == PD_DRIVER and csi.get("volumeHandle"):
        return csi["volumeHandle"]
    return ""


def delete_command(disk):
    """The gcloud command that deletes a disk, or nothing for what is not one."""
    m = DISK_RE.match(disk or "")
    if not m:
        return ""
    project, scope, place, name = m.groups()
    return f"gcloud compute disks delete {name} --project {project} --{scope[:-1]} {place}"


def volumes(pvs):
    """Every volume: its name, reclaim policy, claim (namespace/name, when it
    has or had one), disk and size."""
    out = []
    for pv in items(pvs):
        spec = pv.get("spec") or {}
        ref = spec.get("claimRef") or {}
        out.append({
            "name": (pv.get("metadata") or {}).get("name"),
            "policy": spec.get("persistentVolumeReclaimPolicy") or "Retain",
            "claim": f"{ref.get('namespace')}/{ref.get('name')}" if ref.get("name") else "",
            "disk": disk_of(pv),
            "size": (spec.get("capacity") or {}).get("storage") or "",
        })
    return sorted(out, key=lambda v: v["name"] or "")


def plan(services, pvcs, pvs, delete_retained=False):
    """What goes before the cluster.

    load_balancers  Services to delete
    namespaces      namespaces to delete: each holds a volume claim
    claims          claims to delete by themselves: in a namespace that is
                    never deleted
    set_delete      volumes whose reclaim policy is set to Delete first
                    (delete_retained only)
    deleted         volumes whose disk goes with the claim
    kept            volumes whose disk is kept
    """
    all_claims = claims(pvcs)
    spaces = sorted({c.split("/", 1)[0] for c in all_claims} - set(PROTECTED_NAMESPACES))
    vols = volumes(pvs)
    # A volume no claim ever took is nobody's: it is neither deleted nor kept
    # by a claim going, and its disk (if it has one) was not made here.
    used = [v for v in vols if v["claim"]]
    retained = [v for v in used if v["policy"] != "Delete"]
    return {
        "load_balancers": load_balancers(services),
        "namespaces": spaces,
        "claims": [c for c in all_claims if c.split("/", 1)[0] in PROTECTED_NAMESPACES],
        "set_delete": [v["name"] for v in retained] if delete_retained else [],
        "deleted": used if delete_retained else [v for v in used if v["policy"] == "Delete"],
        "kept": [] if delete_retained else retained,
    }


def remaining(doc, services, pvcs, pvs):
    """What of a plan is still in the cluster: its load balancer Services,
    any volume claim, and the volumes whose disk was to go."""
    going = {v["name"] for v in doc["deleted"]}
    return {
        "load_balancers": [s for s in load_balancers(services) if s in doc["load_balancers"]],
        "claims": claims(pvcs),
        "volumes": [v["name"] for v in volumes(pvs) if v["name"] in going],
    }


def _volume_line(v):
    where = v["disk"] or "not a Google Cloud disk"
    return f"{v['name']} ({v['size']}, claim {v['claim']}, policy {v['policy']}): {where}"


def describe(doc, delete_retained=False):
    """A plan, as lines to read."""
    def block(title, lines, none):
        return [title] + ([f"  - {x}" for x in lines] or [f"  {none}"])

    out = block("Load balancer Services, deleted first (their load balancers go with them):",
                doc["load_balancers"], "none")
    out += block("Namespaces deleted, with everything in them (each holds a volume claim):",
                 doc["namespaces"], "none")
    if doc["claims"]:
        out += block("Volume claims deleted by themselves (their namespace is never deleted):", doc["claims"], "none")
    if doc["set_delete"]:
        out += block("Volumes whose reclaim policy is set to Delete first (delete_retained_disks):",
                     doc["set_delete"], "none")
    out += block("Disks deleted with their claims:", [_volume_line(v) for v in doc["deleted"]], "none")
    if delete_retained:
        out.append("Disks kept: none (delete_retained_disks)")
    else:
        out += block("Disks KEPT (reclaim policy Retain). They go on costing until deleted:",
                     [_volume_line(v) for v in doc["kept"]], "none")
    return out


def kept_report(doc):
    """The kept disks and how to delete each: lines for the run's summary."""
    out = []
    for v in doc["kept"]:
        out.append(_volume_line(v))
        if delete_command(v["disk"]):
            out.append(f"    {delete_command(v['disk'])}")
    return out


# ---------------------------------------------------------------------- DNS
def zones_for(managed_zones, dns_zone):
    """The managed zones (public and private) with the cluster's DNS name."""
    want = dns_zone.rstrip(".").lower() + "."
    return sorted(z["name"] for z in managed_zones or []
                  if str(z.get("dnsName", "")).lower() == want and z.get("name"))


def _owner_of(record):
    """The owner an external-dns ownership record names, or nothing."""
    if record.get("type") != "TXT":
        return ""
    for data in record.get("rrdatas") or []:
        text = str(data).replace('" "', "").strip('"')
        if "heritage=external-dns" not in text:
            continue
        m = re.search(r"external-dns/owner=([^,\"]+)", text)
        if m:
            return m.group(1)
    return ""


def owned_records(record_sets, owner):
    """The record sets external-dns made as `owner` (its txt-owner-id: the
    cluster's name): each ownership record and the record it stands for, as
    (name, type). An ownership record is a TXT record named "<type>-<name>"
    for the record <name> of that type, or (the older format) named as the
    record itself. Nothing another owner's record stands for is ever taken."""
    record_sets = record_sets or []
    have = {(r.get("name"), r.get("type")) for r in record_sets}
    mine, others = [], set()
    for r in record_sets:
        who = _owner_of(r)
        if who == owner:
            mine.append(r["name"])
        elif who:
            others.add(r["name"])

    def stands_for(name):
        first, _, rest = name.partition(".")
        for t in OWNED_TYPES:
            if first.startswith(t + "-") and (first[len(t) + 1:] + "." + rest, t.upper()) in have:
                return [(first[len(t) + 1:] + "." + rest, t.upper())]
        return [(name, t) for t in SAME_NAME_TYPES if (name, t) in have]

    theirs = {target for name in others for target in stands_for(name)}
    out = []
    for name in mine:
        for target in stands_for(name) + [(name, "TXT")]:
            if target not in theirs and target not in out:
                out.append(target)
    return sorted(out)


# ---------------------------------------------------------------------- CLI
def _cluster_lists(a):
    return (load_json(a.services, "Services"), load_json(a.claims, "Volume claims"),
            load_json(a.volumes, "Volumes"))


def cmd_plan(a):
    doc = plan(*_cluster_lists(a), delete_retained=a.delete_retained)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    print("\n".join(describe(doc, a.delete_retained)))


def cmd_list(a):
    doc = load_json(a.plan, "Plan")
    if a.what == "kept":
        lines = kept_report(doc)
    else:
        lines = doc[a.what]
    for line in lines:
        print(line)


def cmd_remaining(a):
    left = remaining(load_json(a.plan, "Plan"), *_cluster_lists(a))
    for what, names in left.items():
        if names:
            print(f"{what.replace('_', ' ')}: {', '.join(names)}")
    sys.exit(1 if any(left.values()) else 0)


def cmd_zones(a):
    for z in zones_for(load_json(a.managed_zones, "Managed zones"), a.dns_zone):
        print(z)


def cmd_owned_records(a):
    for name, kind in owned_records(load_json(a.record_sets, "Record sets"), a.owner):
        print(f"{name}\t{kind}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cluster_lists(s):
        s.add_argument("--services", required=True, help="kubectl get services -A -o json")
        s.add_argument("--claims", required=True, help="kubectl get persistentvolumeclaims -A -o json")
        s.add_argument("--volumes", required=True, help="kubectl get persistentvolumes -o json")

    s = sub.add_parser("plan")
    cluster_lists(s)
    s.add_argument("--delete-retained", action="store_true")
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_plan)
    s = sub.add_parser("list")
    s.add_argument("--plan", required=True)
    s.add_argument("--what", required=True,
                   choices=["load_balancers", "namespaces", "claims", "set_delete", "kept"])
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("remaining")
    s.add_argument("--plan", required=True)
    cluster_lists(s)
    s.set_defaults(fn=cmd_remaining)
    s = sub.add_parser("zones")
    s.add_argument("--managed-zones", required=True)
    s.add_argument("--dns-zone", required=True)
    s.set_defaults(fn=cmd_zones)
    s = sub.add_parser("owned-records")
    s.add_argument("--record-sets", required=True)
    s.add_argument("--owner", required=True)
    s.set_defaults(fn=cmd_owned_records)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
