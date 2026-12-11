<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
# gkemanager-bootstrap

Create GKE clusters for GitOps Manager with Terraform: the Google Cloud
counterpart of [`eksmanager-bootstrap`](https://github.com/gitopsmanager/eksmanager-bootstrap)
and [`aksmanager-bootstrap`](https://github.com/gitopsmanager/aksmanager-bootstrap).
Then install the core stack on the cluster with
[core-stack](https://github.com/gitopsmanager/core-stack)'s `install-core-stack.yml`.
update 10/12/2026

Open source under the [Apache License 2.0](LICENSE). Copyright GitOps Manager, S.L.

> **Beta: not tested.** Written 1 Nov 2026 and never run. The stages were
> validated and the create script tested locally, before the move to Terraform
> 1.17.1; nothing has run with Terraform, in GitHub Actions or against Google
> Cloud. Expect changes, and don't use
> it for clusters you depend on yet.

Terraform is pinned (`scripts/install_terraform.sh 1.17.1` in each workflow) and
never goes backwards: before each `terraform init`, `run_terraform_stage.sh`
reads which Terraform last wrote that state (`scripts/terraform_version_guard.sh`)
and installs that one instead when it is newer.

## What a run does

Actions -> **bootstrap-create-cluster** -> Run workflow, with the cluster's
name (`clusters/<name>.json`). A dry run validates the file and plans stage 1
only.

| Stage | Creates |
|---|---|
| `1-cluster` | The cluster in your VPC and subnet (VPC-native), private nodes, the control plane's DNS-based endpoint, Workload Identity, no release channel (GitOps Manager upgrades it), and a node service account with only logging, monitoring and image-pull roles |
| `identity-cnrm` | Config Connector's own identity (`terraform/cluster-identities/cnrm`): the service account `cnrm-<cluster>`, its Workload Identity binding for `cnrm-system/cnrm-controller-manager-nodepools`, node pool calls through a custom role and actAs on the node service account only, `gom-*` service accounts through a conditioned custom role, and project IAM changes limited to a fixed list of roles. Never deleted or replaced by a run |
| `2-nodepools` | The bootstrap pool only: one node per zone, the size of the file's `general` pool, labelled `sku=general` (Traefik runs on `sku=general`), Workload Identity metadata, auto-repair on and auto-upgrade off |
| `3-platform` | StorageClasses `default-retain` and `default` (as on EKS and AKS); the cluster file's namespaces; the Argo CD admin password in Secret Manager (`<cluster>-argocd-admin-secret`); Workload Identity grants (External Secrets may read the shared services project's secrets, external-dns may manage the Cloud DNS zone); Argo CD from core-stack, and its `infra` project |

Then it records the cluster in `clusters/<name>.outputs.json` (project,
location, network, DNS endpoint), which core-stack's install reads.

The file's own `node_pools` are not made by the create. Install the core stack,
then hand the cluster over (Node pools, "Hand over from the create"): Config
Connector makes them from the CD repo, and the bootstrap pool goes
([`4-handover`](terraform/create-cluster/4-handover/README.md); built, not yet
tested).

Config Connector's identity changes only through
[`bootstrap-cluster-identities.yml`](.github/workflows/bootstrap-cluster-identities.yml)
(mode `create`, or `update` for new grants); a run that would delete or replace
anything is refused.

Each stage is its own state (`gs://<bucket>/projects/<project>/clusters/<name>/<stage>/`),
so re-running is safe. A cancelled run stops Terraform gracefully instead of
killing it mid-write (`scripts/run_terraform_stage.sh`).

## Before the first run

`setup.sh` does the first part (the APIs, the state bucket, an Artifact
Registry repository with the runner image copied in) and prints the rest:
the repository variables, and the roles for core-stack's `terraform/runners-gcp`.

- **A VPC and subnet** with two secondary ranges, for pods and for services,
  and a `/28` free for the control plane (`network.master_cidr`). Today the
  network is an input, not created here (or make one first: "Environments:
  network and DNS from nothing", below).
- **A GCS bucket** for the state.
- **The shared services project's Secret Manager** holding
  `global-cd-repo-secret`: the CD repo's GitHub App, as GitOps Manager writes
  it (a Kubernetes Secret manifest as JSON).
- **A runner:** GitOps Manager's long-job runner on Google Cloud (label
  `gom-gcp-long`, core-stack's `terraform/runners-gcp`) by default, acting as its
  service account. Elsewhere (`CREATE_CLUSTER_RUNNER`, e.g. GitHub's runners),
  Workload Identity Federation from this repo to a service account. Either
  service account needs:
  - in the cluster's project: Kubernetes Engine Admin, Service Account Admin
    and Service Account User (the node service account), Project IAM Admin
    (the node service account's roles, Config Connector's), and Role
    Administrator (Config Connector's two custom roles per cluster);
  - in the shared services project: Secret Manager Admin and Project IAM Admin
    (External Secrets' grant);
  - in the Cloud DNS zone's project: Project IAM Admin (external-dns's grant);
  - on the state bucket: Storage Object Admin;
  - on a Shared VPC subnet, if the subnet is shared: Compute Network User.
- **Repository variables:** listed at the top of
  [`.github/workflows/bootstrap-create-cluster.yml`](.github/workflows/bootstrap-create-cluster.yml).
- **A GitHub App:** the create records `clusters/<cluster>.outputs.json` through
  a pull request squash-merged at once (gitopsmanager/Auto-Commit-Squash-Merge),
  as the App. Install one on this repository with **Contents** and **Pull
  requests** read and write, then set the repository variable
  `GOM_APP_CLIENT_ID` and the secret `GOM_APP_PRIVATE_KEY`. With a required review
  on `main`, let the App bypass it.

## The cluster file

[`clusters/example-gce-dev-gke1.json`](clusters/example-gce-dev-gke1.json):
`name` (2-40 characters), `project`, `location` (a region for a regional
cluster, or a zone), `zone_prefix`, `dns_zone`, `kubernetes_version`
(major.minor; the newest patch in that location is used), `network`,
`node_pools` (one named `general` is required; `count` is per zone) and
`global_namespaces`.

Optional: `dns_project`, the project the Cloud DNS zone is in, where the
create grants external-dns its role. Left out, it is the repository variable
`DNS_PROJECT` (default `SECRETS_PROJECT`), as before.

## Environments: network and DNS from nothing

Opt-in. The create above takes a network and DNS zones that exist already;
these workflows are one way to have them when you start from nothing. Leave
them alone and nothing changes: no existing workflow reads an environment
file, and `setup.sh` makes nothing for them unless asked.

> **Written 10 Dec 2026, revised 11 Dec 2026; validated locally; never run in
> a cloud.** What was checked: `terraform validate` on the three new units;
> the helper's unit tests (`python3 scripts/test_environment.py`); the
> workflows' YAML and step scripts for syntax; `setup.sh` and
> `scripts/run_terraform_stage.sh` against stand-ins for `gcloud` and
> `terraform` (with the new switches unset, both make the same calls as
> before). Untested, all of it for the first real run to find:
>
> - the sign-ins from GitHub's runners: the pool, the provider's condition,
>   and each service account's principal, which is the token's `workflow_ref`
>   (a value with `/` and `@` in a `principalSet`);
> - the conditioned grants: each unit's own state folder only, and the
>   `-dns-zone-certs` secrets only. Whether Secret Manager lets a secret be
>   *created* under that condition is the least certain. If the first
>   `lets-encrypt` run is refused creating the secret, create the empty
>   secret once by hand with the label `managed-by=terraform`
>   (`gcloud secrets create <name>-dns-zone-certs --labels managed-by=terraform`)
>   and import it, or replace the grant with an unconditioned
>   `roles/secretmanager.admin` for `gom-environment-certs` and accept that
>   it can then read every secret in the shared services project;
> - if Terraform is refused the state, the same choice for the bucket: an
>   unconditioned `roles/storage.objectAdmin` lets that sign-in read every
>   state in it, the clusters' included;
> - the certificates' custom DNS role (whether lego needs a permission more);
> - every Terraform apply and destroy; the record's pull request; `gcloud`
>   being on `ubuntu-24.04`; the forced deletion of records; DNS-01 through
>   lego's `gcloud` provider with the runner's federated credentials; the
>   staging to production switch.

The unit is the environment (`dev`, `prod`), not the cluster: one network and
one pair of zones that the environment's clusters share.

### The environment file

One per environment: `environments/<environment>.json`. Copy
[`environments/example-dev.json`](environments/example-dev.json);
[`environments/environment.schema.json`](environments/environment.schema.json)
describes it for editors, and `scripts/environment.py validate` is the check
the workflows run.

```json
{
  "name": "dev",
  "domain": "acme.com",
  "project": "acme-dev",
  "region": "europe-west1",
  "network": { "create": true, "cidr": "10.20.0.0/16" },
  "nat": { "create": true },
  "dns": {
    "public_zone": { "create": true },
    "private_zone": { "create": true }
  }
}
```

Two names. The workflows' `environment` input is the file's name without
`.json` (`example-dev` for the example); it also names the state and the
record (`environments/<environment>.outputs.json`). `name` inside the file
names what is made: the resources (`<name>-vpc`, ...) and the DNS zone prefix.
The zones are `<name>.gcp.<domain>` (`dev.gcp.acme.com`), public and private
with the same name, and the zone certificate's secret is
`<name>-dns-zone-certs`. They may be the same word, and usually are.

Every piece has a switch. `create: true` makes it here; `create: false` is
today's behaviour, bring your own, and the file names the existing thing
instead, or nothing:

| Piece | `create: true` | `create: false` |
|---|---|---|
| `network` | A VPC `<name>-vpc` (custom mode) and one subnet `<name>-gke` in `region` with Private Google Access, carved from `cidr` (a private range, `/8` to `/20`): nodes the first sixteenth, services the second (`<name>-gke-services`), pods the upper half (`<name>-gke-pods`) | Name all four of `network`, `subnetwork`, `pods_range`, `services_range` (the existing VPC, its subnet in the region, the subnet's two secondary ranges), or none |
| `nat` | A Cloud Router `<name>-nat-router` and one Cloud NAT `<name>-nat` for the whole network in `region`. Needs a network, made here or named | No NAT is made |
| `dns.public_zone` | The public Cloud DNS zone, `<name>-gcp-public` | Optionally `managed_zone` (the existing zone's Cloud DNS name) and `project` (when it is not the environment's) |
| `dns.private_zone` | The private zone, `<name>-gcp-private`, attached to the network. Needs a network, made here or named | The same two optional keys |

Dependencies are checked before anything is created, each with a message that
says what to change: a NAT or a private zone with no network, a network with
only some of its names, a zone project without a zone.

### Before the first run

`setup.sh` with the switch `ENVIRONMENTS=1` (off by default; without it the
script does exactly what it did) and `GITHUB_REPO=<owner>/<this repo>` makes
the sign-ins: one workload identity pool and provider that accept only this
repository's `main` branch (`ENVIRONMENTS_BRANCH`), and a service account per
workflow, in the shared services project. Each can be acted as by its own
workflow file only (the token's `workflow_ref`:
`<owner>/<repo>/.github/workflows/<file>@refs/heads/main`), and holds only
what that workflow needs:

| Service account | Only this workflow | In each environment project (`ENVIRONMENT_PROJECTS`, default `CLUSTER_PROJECTS`) | In the shared services project | In the state bucket |
|---|---|---|---|---|
| `gom-environment-network` | `environment-network.yml` | `roles/compute.networkAdmin` | nothing | `roles/storage.objectAdmin`, only under `environments/<environment>/network/` |
| `gom-environment-dns` | `environment-dns.yml` | `roles/dns.admin` | nothing | the same, only under `environments/<environment>/dns/` |
| `gom-environment-certs` | `lets-encrypt.yml` | a custom role, `gomEnvironmentCertsDns`: read zones, and read and write record sets and their changes (the DNS-01 challenge). It cannot make or delete a zone | `roles/secretmanager.admin`, only on secrets named `<prefix>-dns-zone-certs` | the same, only under `environments/<environment>/lets-encrypt/` (this state holds the certificate's private key) |

So the network's sign-in has no DNS and no secret rights, none of the three
reads a cluster's state or another unit's, and renaming a workflow file ends
its sign-in until `setup.sh` is run again. `environment-cluster-file.yml` does
not sign in to Google Cloud at all.

It prints four repository variables to set:
`ENVIRONMENTS_WORKLOAD_IDENTITY_PROVIDER`,
`ENVIRONMENTS_NETWORK_SERVICE_ACCOUNT`, `ENVIRONMENTS_DNS_SERVICE_ACCOUNT` and
`ENVIRONMENTS_CERTS_SERVICE_ACCOUNT`. They are these workflows' own: the
create's optional `GCP_WORKLOAD_IDENTITY_PROVIDER` is not touched.

These workflows run on GitHub's own runners (`ubuntu-24.04`), not on
GitOps Manager's (`gom-*`): those live inside a network, and here there may
be none yet. They use the `gcloud` that is on that runner, and stop with a
message saying so if it is not there. They also need what the create needs
for its record: the state bucket (`CREATE_CLUSTER_STATE_BUCKET`) and the
GitHub App (`GOM_APP_CLIENT_ID`, `GOM_APP_PRIVATE_KEY`).

### The order of runs

Each is its own workflow, and each records what the next reads; there is no
"run all" yet. The inputs are `environment`, `action` (`apply` or `destroy`),
`dry_run` (plan only; changes nothing), and `confirm` and `force` (below).

1. **environment-network** (`action: apply`): the network and the NAT,
   `terraform/environment/network`. Records the network in
   `environments/<environment>.outputs.json`; with `network.create` false it
   records the existing one the file names.
2. **environment-dns** (`action: apply`): the zones,
   `terraform/environment/dns`. Records them, and prints the public zone's
   name servers. **Add those as NS records for `<name>.gcp.<domain>` at your
   registrar or in the parent zone**: nothing here can do that, and until it
   is done nothing outside resolves the zone.
3. **lets-encrypt** (optional): the zone's wildcard certificate, below.
4. **environment-cluster-file**: writes `clusters/<cluster>.json` from the
   environment and its record, plus the cluster's name, Kubernetes version,
   location, control plane range and pool sizes. It is checked with the
   create's own validation. After that the file is yours to edit, and a
   second run for the same cluster is refused rather than overwriting it.
   Each cluster on a network needs its own `master_cidr`. The file names the
   zone's project (`dns_project`), so nothing depends on the repository's
   `DNS_PROJECT`.
5. **bootstrap-create-cluster**, as before, with that cluster name.

An apply only adds and changes. When its plan would delete or replace
anything (a changed `cidr` replaces the subnet), it is refused before it is
applied, listing what; run it again with `force` if that is what you mean.

The two Terraform units each have their own state per environment, in the
create's bucket: `gs://<bucket>/environments/<environment>/network/` and
`.../dns/`. One can be changed or destroyed without touching the other, or
any cluster's.

### Let's Encrypt

**lets-encrypt** issues `*.<name>.gcp.<domain>` by DNS-01 against the
environment's public zone and stores it in the shared services project's
Secret Manager as `<name>-dns-zone-certs` (`tls.crt` with the full chain,
`tls.key`, `ca.crt`), which core-stack's zone certificate ExternalSecrets
read. It is the Google Cloud port of
[`eksmanager-bootstrap`](https://github.com/gitopsmanager/eksmanager-bootstrap)'s
pipeline (`terraform/lets-encrypt`), with its own state
(`.../environments/<environment>/lets-encrypt/`, which holds the private
key). Set the repository variable `LETS_ENCRYPT_EMAIL` first: a real,
monitored address.

Run it with `staging` on first (the default): Let's Encrypt's staging
certificates chain to an untrusted root, but its rate limits forgive a
mistake, and production allows only 5 certificates a week for the same name.
When the whole path works, run it with `staging` off: the real certificate
replaces the staging one in that run. Leave it off after that.

A run refuses, before anything is issued: a `<name>-dns-zone-certs` it did
not write (a certificate saved by hand is never overwritten); `staging` on
when the secret holds a production certificate; a zone that is not delegated
yet; and an empty state when the secret is already there.

**Renewal is by hand.** Nothing is scheduled: run the workflow again, with
`staging` off, before the certificate runs out. Let's Encrypt's certificates
last 90 days; a run reissues only when fewer than 30 are left and changes
nothing before that, so a run every month or two is enough and an extra one
costs nothing.

### Teardown

In reverse, and each step refuses when something still depends on it:

1. The clusters, and their `clusters/<cluster>.json`.
2. **environment-dns** with `action: destroy`. Refused while a
   `clusters/*.json` still uses the zone, or a zone still holds records other
   than its own NS and SOA.
3. **environment-network** with `action: destroy`. Refused while a
   `clusters/*.json` is still on the network, or the record still holds the
   private zone.

A destroy needs `confirm` set to the same value as `environment`, removes
only what its unit made (an existing network or zone the file names is never
touched), and takes its section out of
`environments/<environment>.outputs.json`. `force` goes on in spite of a
refusal: for DNS it first deletes the records left in the zones. `dry_run`
shows the destroy plan. The certificate's secret is kept (`prevent_destroy`):
delete it by hand if you mean to. Afterwards remove the NS records at the
registrar.

### One project, or several

The example puts everything in one project. Nothing assumes that: each
environment file names its own `project`, and its network, zones and clusters
follow it; each cluster file names its zone's project. To add an environment
in a second project:

1. `ENVIRONMENTS=1 ENVIRONMENT_PROJECTS="<first> <second>" ./setup.sh` again
   (safe to re-run): it enables the APIs in the new project and grants the
   three sign-ins their roles there. Add the project to `CLUSTER_PROJECTS` too
   if clusters will go in it, and give the create's runner its roles there
   (Before the first run, above), Project IAM Admin among them for
   external-dns's grant.
2. A second file, `environments/prod.json`, with `"project": "<second>"`.
3. The same runs, with `environment: prod`.

### Not built

- A private resolver, or inbound DNS forwarding from other networks into the
  private zone.
- Google service accounts for external-dns and cert-manager. On Google Cloud
  the create already grants a cluster's workloads their roles directly, by
  Kubernetes service account (stage `3-platform`), so the DNS unit makes no
  identity.
- Scheduled certificate renewal: by decision, for now, the workflow is run by
  hand.
- A Shared VPC (a network in another project than the clusters').
- Firewall rules: the VPC denies all ingress and GKE adds its own.
- One run for everything.

## Not here yet

- Writing the secrets (`global-cd-repo-secret`, the GitHub App's) into the
  shared services project: the GUI does it on the SaaS; by hand otherwise.
- The cluster monitor on Google Cloud is core-stack's (`terraform/cluster-monitor-gcp`).
