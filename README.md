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

**Starting with nothing?** "Try it from nothing", below, makes the network,
the DNS zones, a runner and a first cluster end to end, as a try-out.

Terraform is pinned (`scripts/install_terraform.sh 1.17.1` in each workflow) and
never goes backwards: before each `terraform init`, `run_terraform_stage.sh`
reads which Terraform last wrote that state (`scripts/terraform_version_guard.sh`)
and installs that one instead when it is newer.

## What a run does

Actions -> **bootstrap-create-cluster** -> Run workflow, with the cluster's
name (`clusters/<name>.json`). A dry run validates the file and plans stages 0
and 1 only. With `environment`, a cluster that has no file yet gets one
written and committed first ("Try it from nothing", step 7).

| Stage | Creates |
|---|---|
| `0-network` | Only when the cluster file says `network.create: true` (a file the create wrote from an environment): the cluster's own subnet in the one network, with its pods range, on the file's block. Otherwise nothing |
| `1-cluster` | The cluster in your VPC and subnet (VPC-native), private nodes, the control plane's DNS-based endpoint, Workload Identity, the REGULAR release channel with a maintenance window ("GKE's own upgrades", below), and a node service account with only logging, monitoring and image-pull roles (image pull also in the shared services project, where the example app's image is kept) |
| `identity-cnrm` | Config Connector's own identity (`terraform/cluster-identities/cnrm`): the service account `cnrm-<cluster>`, its Workload Identity binding for `cnrm-system/cnrm-controller-manager-nodepools`, node pool calls through a custom role and actAs on the node service account only, `gom-*` service accounts through a conditioned custom role, and project IAM changes limited to a fixed list of roles. Never deleted or replaced by a run |
| `2-nodepools` | The bootstrap pool only: one node per zone, the size of the file's `general` pool, labelled `sku=general` (Traefik runs on `sku=general`), Workload Identity metadata, auto-repair and auto-upgrade on (GKE keeps the nodes patched, in the cluster's maintenance window) |
| `3-platform` | StorageClasses `default-retain` and `default` (as on EKS and AKS); the cluster file's namespaces; the Argo CD admin password in Secret Manager (`gkemanager-<cluster>-argocd-admin-secret`); Workload Identity grants (External Secrets may read, in the shared services project, the secrets named `gkemanager-*` and its own zone's certificate, and no other; external-dns may manage the Cloud DNS zone); Argo CD from core-stack, and its `infra` project |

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
Registry repository with the runner image copied in, and the settings, which
it stores in Parameter Manager) and prints the rest: the roles for
core-stack's `terraform/runners-gcp`.
With nothing in place yet, "Try it from nothing" (below) makes the network,
the zones and a runner as well, and replaces the first and fourth points here.

- **A VPC and subnet** with a secondary range for pods. Optional: one for
  services (`network.services_range`; without it GKE uses its own managed
  range) and a `/28` for the control plane (`network.master_cidr`; without
  it the control plane takes an address from the subnet).
- **A GCS bucket** for the state.
- **The shared services project's Secret Manager** holding
  `gkemanager-global-cd-repo-secret`: the CD repo's GitHub App, as GitOps Manager writes
  it (a Kubernetes Secret manifest as JSON).
- **A runner** on the network with the label `gom-gcp-long`: GitOps
  Manager's long-job runner on Google Cloud (the subscription's, core-stack's
  `terraform/runners-gcp`) or the one shared services make, acting as its
  service account. The runner's name is fixed, and the workflows act as the
  runner's own identity: there is no sign-in from GitHub. Either service
  account needs:
  - in the cluster's project: Kubernetes Engine Admin, Service Account Admin
    and Service Account User (the node service account), Project IAM Admin
    (the node service account's roles, Config Connector's). Config
    Connector's two custom roles (`gomCnrmNodePools`, `gomCnrmAppAccounts`)
    are the project's, made by `setup.sh`, so the create needs no right to
    make roles;
  - in the shared services project: Secret Manager Admin and Project IAM Admin
    (External Secrets' grant), and Parameter Manager Parameter Viewer (the
    settings);
  - in the Cloud DNS zone's project: Project IAM Admin (external-dns's grant);
  - on the state bucket: Storage Object Admin;
  - on a Shared VPC subnet, if the subnet is shared: Compute Network User;
    and, for a cluster whose subnet the create makes, Compute Network Admin
    in the network's project (it makes the subnet and says who may use it).

  **A cluster created before 23 Dec 2026** has a pair of custom roles of its
  own (`gomCnrmNodePools_<cluster>`, `gomCnrmAppAccounts_<cluster>`). Before
  the next `bootstrap-cluster-identities` run for it, run `setup.sh` again
  (it makes the project's two roles). The run then grants the new roles and
  lets go of the old pair without deleting it; delete the old pair by hand
  afterwards (`gcloud iam roles delete gomCnrmNodePools_<cluster> --project <project>`,
  with `_` for each `-` in the cluster's name).
- **Settings:** the state bucket, the shared services project, the CD repo
  and the core-stack release, listed at the top of
  [`.github/workflows/bootstrap-create-cluster.yml`](.github/workflows/bootstrap-create-cluster.yml).
  `setup.sh` stores them in Parameter Manager, in the shared services project
  (one parameter, `gom-bootstrap-settings`), and the workflows read them there
  on the runner, as the runner's own identity. `bash scripts/settings.sh show
  --project <project>` lists them and `... write ... --set NAME=VALUE` changes
  one. No GitHub variable is read.
- **A GitHub App:** the create records `clusters/<cluster>.outputs.json` through
  a pull request squash-merged at once (gitopsmanager/Auto-Commit-Squash-Merge),
  as the App. `scripts/create-apps.sh --record-repo` makes it, installs it and
  stores it in Secret Manager as `gom-record-github-app`, where the workflows
  read it on the runner: its key is never put on GitHub. With a required
  review on `main`, let the App bypass it.

## The cluster file

[`clusters/examples/example-gce-dev-gke1.json`](clusters/examples/example-gce-dev-gke1.json):
`name` (2-40 characters), `project`, `location` (a region for a regional
cluster, or a zone), `zone_prefix`, `dns_zone`, `kubernetes_version`
(major.minor; the newest patch in that location is used), `network`,
`node_pools` (one named `general` is required; `count` is per zone) and
`global_namespaces`.

**The size of `general`.** `e2-standard-8` (8 CPUs) is recommended, and is what
a generated file has. `e2-standard-4` (4 CPUs) is the least the create accepts,
and fits the core stack without Headlamp and ECK, with little to spare. Anything
smaller is refused, because the stack does not fit: the bootstrap node is made
the size of `general`, and on 2 CPUs Argo CD, Config Connector and External
Secrets fill it before Traefik's pod arrives, so Traefik never becomes ready;
and after the handover a single 2-CPU node cannot hold the stack at all. One
`e2-standard-4` costs what two `e2-standard-2` cost.

`network` is one of two shapes. Naming what exists, as the example does:
`network`, `subnetwork`, `pods_range`, and optionally `services_range`,
`master_cidr` and `project` (the network's project, when it is not the
cluster's: a Shared VPC). Or made by the create, as in a file the create
writes from an environment: `create: true`, `project`, `network`,
`subnetwork`, `pods_range`, and the cluster's `block`, `nodes_cidr` and
`pods_cidr` and `services_cidr` (take that key out, before the first create, for GKE's own managed Services range). A create is refused when the
block overlaps another cluster file's.

Optional: `dns_project`, the project the Cloud DNS zone is in, where the
create grants external-dns its role. Left out, it is the setting
`DNS_PROJECT` (default `SECRETS_PROJECT`), as before.

### GKE's own upgrades

The cluster is in GKE's REGULAR release channel, and GKE upgrades it by
itself: patches of the control plane and the nodes, and the next Kubernetes
minor when the channel moves to it. `maintenance` says when, and how much.
A file the create writes holds the defaults, to be changed; a file without
the key gets the same:

```json
"maintenance": { "days": ["SA"], "start_utc": "00:00", "hours": 8, "minor_upgrades": true }
```

| Key | What it is |
|---|---|
| `days` | The days a window opens on: `MO` `TU` `WE` `TH` `FR` `SA` `SU`, one or more |
| `start_utc` | When it opens, `HH:MM` |
| `hours` | How long it stays open, 4 to 24. GKE takes no window shorter than 4 hours, and asks for 48 hours of windows in any 92 days: one day a week is enough |
| `minor_upgrades` | `true`: GKE also moves the cluster to the next Kubernetes minor. `false`: patches only, and the minor moves when you upgrade it, or when it reaches its end of support, where GKE moves it regardless |

- **The times are UTC, and so are the days.** `SA` at `00:00` is Friday
  evening in the Americas and Saturday morning in Asia: choose the day and
  hour by your own clock.
- **Node pools follow the cluster's window**, the ones core-stack's
  `nodepools` component makes included.
- **What does not wait for the window:** an upgrade you start yourself,
  control plane repairs, and what Google does for a critical security fix or
  at a version's end of support.
- **An upgrade that outlasts the window** is paused where GKE can, and goes
  on in the next.
- **To change it,** edit the file and run **bootstrap-create-cluster**
  again: the cluster is updated in place.

## Try it from nothing

Opt-in, and a **try-out**: everything needed to see a GKE cluster with the
core stack and an example app working, made from empty projects. It is
deliberately small and simple, with one network, one NAT, one runner that
does one job at a time and one broad identity. It is something to try, not a
design for production. Leave it alone and nothing changes: the create above
still takes a network, zones and a runner that exist already, and `setup.sh`
makes nothing for this unless asked.

> **Written 10-11 Dec 2026, redesigned 23-24 Dec 2026; checked locally; never
> run in a cloud.** What was checked: every Terraform unit validates
> (`terraform validate`); the helpers' unit tests
> (`scripts/test_environment.py`, `scripts/test_create_apps.py`,
> `scripts/test_settings.py`); the workflows' YAML and the syntax of every
> step; `setup.sh`, the settings, the App token and the shared services start
> button against a stand-in `gcloud`, with Terraform itself stubbed out.
> Untested, all of it for the first real run to find:
>
> - the Shared VPC grants: the host role and the firewall-only custom role
>   `setup.sh` gives GKE's service agent (whether GKE needs a permission
>   more than the six Google lists), and the per-subnet Compute Network User
>   grants the create and shared services make for GKE's, the Google APIs'
>   and Cloud Run's service agents;
> - Cloud Run's use of a subnet in another project;
> - the runner: the worker pool with two containers, its registration as a
>   GitHub App, and Cloud Run restarting it after each job;
> - that the runner resolves a private zone's names, and reaches Argo CD;
> - the resolver's address appearing in the shared services subnet;
> - attaching a private zone to a network in another project;
> - the Cloud Build build: running as a service account of its own, with its
>   source in the state bucket; Google's Cloud SDK image having what the
>   build's script uses; and whether `gom-shared-services` holds enough to
>   make everything in `terraform/shared-services` (the error names what is
>   missing: add it in `setup.sh`);
> - Parameter Manager through `gcloud` (the `parametermanager` commands need
>   a recent `gcloud`, on your machine and in the runner image);
> - the certificate job: starting it with an environment's name, the weekly
>   start by Cloud Scheduler, and the job reading its script from the bucket;
> - what the runner needs to start a build and the job
>   (`roles/cloudbuild.builds.editor`, `roles/run.jobsExecutorWithOverrides`,
>   `roles/run.viewer`): the least certain of the runner's grants;
> - the conditioned grants: each identity's own folders of the state bucket
>   only, and the `-dns-zone-certs` secrets only. Whether Secret Manager lets
>   a secret be *created* under that condition is the least certain. If the
>   first certificate run is refused creating the secret, create the empty
>   secret once by hand with the label `managed-by=terraform`
>   (`gcloud secrets create gkemanagerzones-<name>-dns-zone-certs --labels managed-by=terraform`)
>   and import it, or replace the grant with an unconditioned
>   `roles/secretmanager.admin` for `gom-lets-encrypt` and accept that it
>   can then read every secret in the shared services project;
> - if Terraform is refused the state, the same choice for the bucket: an
>   unconditioned `roles/storage.objectAdmin` lets that identity read every
>   state in it, the clusters' included;
> - the certificates' custom DNS role (whether lego needs a permission more);
> - every Terraform apply and destroy; the records' pull requests; the forced
>   deletion of records; DNS-01 through lego's `gcloud` provider as the job's
>   service account; the staging to production switch;
> - every DNS server command under "DNS" below.
>
> When a run is refused a permission, the error names it. Tell us (an issue),
> or fix it and open a pull request: this repo is open source.

### What you need

- **Google Cloud projects.** Three by default: a network project, a shared
  services project (secrets, the registry, the runner, the state) and one
  project per environment (its clusters and zones). That needs a **Google
  Cloud Organization**, because sharing a network between projects (Shared
  VPC) only works inside one. Without an organization, use **one project for
  everything**: it works the same, and nothing is shared out.
- **A GitHub organization.** The runner registers on the organization, as a
  GitHub App. A personal account is refused. Your copies of this repo, of
  [core-stack](https://github.com/gitopsmanager/core-stack) and your CD repo
  all belong to it. Keep the copies **private**: an organization's default
  runner group does not serve public repositories unless you allow that, and
  you should not allow it for a runner with this identity.
- **Some form of VPN into the network.** The cluster's Argo CD, Headlamp and
  the example app are private: they answer on the network's own addresses.
  Nothing here makes a VPN. Bring one (Cloud VPN to your office, or a small
  VM of your own on the shared services subnet running WireGuard or the
  like, with the firewall rule it needs: the network denies all ingress
  otherwise). Without one everything still installs; you just cannot open it.
- **A domain you own**, to delegate a zone from.
- On your own machine, for the scripts: a recent `gcloud` (signed in as an
  Owner of the projects), `crane`, `openssl`, `curl`, Python 3.11 or newer.
  On Windows, Git Bash.

### What it costs while it is up

Nothing here is free to leave running. Standing charges, whether or not you
use them: the Cloud NAT gateway; the runner (one Cloud Run instance that is
always on: 2 vCPU and 4 GiB, plus a 1 vCPU sidecar); each cluster's GKE fee
and its nodes; a little for the zones, the registry, the secrets and the
state. Look the current prices up for your region before you start, and tear
it down when you are done ("Teardown", below): destroying shared services
removes the network, the NAT and the runner.

### The two files

**Shared services**, one file: `shared-services/shared-services.json`. Copy
[`shared-services/examples/example.json`](shared-services/examples/example.json);
[`shared-services/shared-services.schema.json`](shared-services/shared-services.schema.json)
describes it for editors.

```json
{
  "name": "gom",
  "project": "acme-shared",
  "network_project": "acme-network",
  "region": "europe-west1",
  "network": { "create": true, "range": "10.80.0.0/12", "cidr": "10.80.0.0/24" },
  "nat": { "create": true },
  "resolver": { "create": true },
  "runner": { "create": true, "github_org": "acme" },
  "lets_encrypt": { "create": true }
}
```

| Piece | `create: true` | `create: false` |
|---|---|---|
| `network` | The one VPC, `<name>-vpc` (custom mode), in `network_project` (left out: `project`), and the shared services subnet `<name>-shared-services` on `cidr` (a `/20` to a `/26`). `range` is what shared services and every environment take their ranges from | Name `network` and `subnetwork`: an existing VPC and its subnet in `region` for shared services. `range` is optional |
| `nat` | A Cloud Router `<name>-nat-router` and one Cloud NAT `<name>-nat` for the whole network in `region`: every cluster's way out | No NAT is made |
| `resolver` | Inbound DNS forwarding on the network: an address in the shared services subnet that DNS servers outside Google Cloud forward the environments' zones to ("DNS", below). No standing charge that we found | None |
| `runner` | One GitHub Actions runner, always on, registered on `github_org` with the labels `gom-gcp-long` and `gom-gcp-adhoc`. Optional: `labels`, `cpu` (default `"2"`), `memory` (default `"4Gi"`) | None: bring a runner of your own on the network with those labels |
| `lets_encrypt` | The certificate job (a Cloud Run job, `<name>-lets-encrypt`) and its weekly start by Cloud Scheduler: it issues and renews each environment's wildcard certificate ("Let's Encrypt", below). Optional: `schedule` (a cron line in UTC, default `17 3 * * 1`: Mondays at 03:17). Left out of the file, it is off | No job: no certificates from here |

**An environment**, one file each: `environments/<environment>.json`. Copy
[`environments/examples/example-dev.json`](environments/examples/example-dev.json);
[`environments/environment.schema.json`](environments/environment.schema.json)
describes it.

```json
{
  "name": "dev",
  "domain": "acme.com",
  "project": "acme-dev",
  "region": "europe-west1",
  "network": { "cidr": "10.81.0.0/16" },
  "dns": {
    "public_zone": { "create": true },
    "private_zone": { "create": true }
  }
}
```

Two names. The workflows' `environment` input is the file's name without
`.json`; it also names the state and the record
(`environments/<environment>.outputs.json`). `name` inside the file is the
DNS zone prefix: the zones are `<name>.gcp.<domain>` (`dev.gcp.acme.com`),
public and private with the same name, and the zone certificate's secret is
`gkemanagerzones-<name>-dns-zone-certs`. They may be the same word, and usually are.

| Piece | What it is |
|---|---|
| `network.cidr` | The environment's range of the one network: inside the shared file's `range`, apart from the shared services subnet and from every other environment. Each cluster takes a `/19` of it, so a `/16` holds 8 clusters. Leave `network` out when the environment's clusters name subnets that exist already |
| `region` | The shared services region: the one NAT is there |
| `dns.public_zone` | `create: true`: the public Cloud DNS zone, `<name>-gcp-public`. `create: false`: optionally `managed_zone` (an existing zone's Cloud DNS name) and `project` |
| `dns.private_zone` | `create: true`: the private zone, `<name>-gcp-private`, attached to the one network, so the runner and the resolver both answer for it. `create: false`: the same two optional keys |

Everything is checked before anything is created, each with a message that
says what to change: ranges that overlap or fall outside, a region that is
not the shared one, a zone project without a zone. An environment file from
before 23 Dec 2026 (with `nat`, or `network.create`) is refused with the
reason; there is no migration, rewrite it in the new shape.

### Addresses

One private range per cloud, so the three never overlap if you connect them
later: AWS `10.16.0.0/12`, Azure `10.64.0.0/12`, Google Cloud
`10.80.0.0/12`. Within Google Cloud's, the first `/16` (`10.80.0.0/16`) is
shared services, and each environment takes the next `/16` (`10.81.0.0/16`
for the first).

A cluster takes a `/19` block of its environment's range, the first one no
other cluster file holds:

| Part of the block | Size | For |
|---|---|---|
| Nodes: the first `/23` | about 500 addresses | The cluster's own subnet, named after the cluster |
| Pods: the upper half, a `/20` | 16 nodes of 110 pods (each node takes a `/24`) | The subnet's secondary range `<cluster>-pods` |
| Services: the second `/22` | about 1,000 Services | The subnet's secondary range `<cluster>-services` (`services_cidr` in the cluster file) |
| The rest | | Free: a second pods range |

Services get a range of the cluster's own, so the create does not depend on
GKE's managed Services range (`34.118.224.0/20`) being offered on a Shared
VPC, which Google's pages do not confirm. To use the managed range instead,
take `services_cidr` out of the cluster file before the first create
(`file_only` writes the file and stops). The control plane takes a private
address from the nodes' subnet and needs no range of yours. Sixteen nodes is
the try-out's ceiling; for more, write the cluster file's ranges by hand.

### The order of steps

Nothing is set on GitHub: no repository variable and no secret. The settings
are kept in Parameter Manager and the Apps in Secret Manager, both in the
shared services project, and every workflow reads them on the runner.

On your own machine (Git Bash on Windows), from a checkout of your copy of
this repo:

1. **`setup.sh`**, with the try-out's switches and the settings:

   ```bash
   SHARED_PROJECT=acme-shared REGION=europe-west1 CLUSTER_PROJECTS="acme-dev" \
   NETWORK_PROJECT=acme-network ENVIRONMENTS=1 RUNNER=1 \
   RUNNER_IMAGE=ghcr.io/gitopsmanager/runner@sha256:<digest> \
   CD_REPO=acme/continuous-deployment CORE_STACK_REF=v0.1.0-alpha.10 \
   LETS_ENCRYPT_EMAIL=you@acme.com \
   bash setup.sh
   ```

   With one project, name it in all three of `SHARED_PROJECT`,
   `CLUSTER_PROJECTS` and `NETWORK_PROJECT`. `RUNNER_IMAGE` is the newest
   runner image by digest, from
   [runner-images](https://github.com/gitopsmanager/runner-images); it is
   copied into your own Artifact Registry, which is where Cloud Run runs it
   from. `CORE_STACK_REF` is the core-stack release (`v0.1.0-alpha.9` or
   later: the one that carries the runner's scripts and reads the CD App
   from Secret Manager). `LETS_ENCRYPT_EMAIL` is a real, monitored address.
   It makes the state bucket, the registry, the identities ("The
   identities", below) and stores the settings. Safe to re-run; a setting
   left out keeps its stored value, and
   `bash scripts/settings.sh show --project acme-shared` lists them.
2. **`scripts/create-apps.sh`**, which makes the three GitHub Apps in your
   browser and stores them in the shared services project's Secret Manager:

   ```bash
   bash scripts/create-apps.sh --org acme --project acme-shared \
     --cd-repo acme/continuous-deployment \
     --record-repo acme/gkemanager-bootstrap --record-repo acme/core-stack
   ```

   The runner App (`gom-runner-github-app`) registers the runner. The CD App
   (`gkemanager-global-cd-repo-secret`) is how Argo CD reads your CD repo and the
   workflows write to it. The record App (`gom-record-github-app`) commits
   the cluster files and records to your copy of this repo and reads your
   copy of core-stack: name both with `--record-repo`. All three are read
   from Secret Manager on the runner; no key is put on GitHub.

   The runner App is stored a second time, as
   `gkemanager-global-arc-global-arc-runner-<org>`: the core stack's deploy runner set
   on a cluster registers on your organization as that same App (step 8).
   Apps made before this copy existed get it, with no new App and no
   browser, from
   `bash scripts/create-apps.sh --org acme --project acme-shared --arc-secret-only`.
3. **The two files**: copy `shared-services/examples/example.json` to
   `shared-services/shared-services.json` and
   `environments/examples/example-dev.json` to `environments/dev.json`, set
   your projects, domain and GitHub organization, and commit and push them.
   The examples sit in a folder of their own so they are never taken for a
   real environment or cluster: only the files directly in `environments/`
   and `clusters/` count.
4. **Shared services**: the network, the NAT, the resolver, the runner and
   the certificate job (`terraform/shared-services`).

   ```bash
   bash scripts/shared-services.sh apply
   ```

   This is a start button. The work runs inside Google Cloud, as a Cloud
   Build build with an identity of its own, so it needs no runner: it makes
   the first one. The script waits, prints the build's log, and ends with
   what was made and the resolver's address
   (`gs://<bucket>/shared-services/shared-services.outputs.json`). A few
   minutes later the runner shows in the organization's Settings > Actions >
   Runners. `plan` in place of `apply` shows what would change. If the build
   is refused a permission straight after step 1, wait a minute and run it
   again: a new grant takes a moment to hold.

Then in GitHub Actions, in this order, all of it on the runner. Each records
what the next reads; there is no "run all". The inputs are `action` (`apply`
or `destroy`), `dry_run` (plan only; changes nothing), and `confirm` and
`force` (below).

5. **environment-dns** (`environment: dev`, `apply`): the zones,
   `terraform/environment/dns`. It prints the public zone's name servers.
   **Add those as NS records for `dev.gcp.<domain>` in the parent zone**
   ("DNS", below): nothing here can do that, and until it is done nothing
   outside resolves the zone, Let's Encrypt included.
6. **lets-encrypt** (`environment: dev`): the zone's wildcard certificate,
   below. With `staging` on first, then off. Once: renewal is automatic.
7. **bootstrap-create-cluster** with `cluster` (a new name, e.g.
   `gce-dev-gke1`) and `environment: dev`. It writes
   `clusters/<cluster>.json` (the next free block, and Kubernetes one minor
   behind the newest in the region unless `kubernetes_version` says),
   commits it, makes the cluster's subnet (stage `0-network`) and creates
   the cluster. The file is yours to edit from then on and is never
   rewritten; `file_only` stops after the commit, to edit it before anything
   is created.
8. **The core stack**, from your copy of core-stack: copy
   `stacks/example-gcp.json` to `stacks/<cluster>.json` and set the
   projects, the zone and `cd_repo`. Headlamp signs people in through Entra
   ID: without the sign-in the identity bootstrap writes
   (`gkemanager-global-headlamp-oidc` in Secret Manager), set `install_headlamp` to
   `false` in that file, or the install stops before it installs anything.
   `install_arc` (on) installs the GitHub Actions runner controller and one
   deploy runner set, `gcp-linux-self-hosted-deploy-runner`, which registers
   on the stack file's `github_org` as the runner App that step 2 stored a
   second time; a workflow in that organization then runs on the cluster
   with `runs-on: gcp-linux-self-hosted-deploy-runner`. The build runner
   set, which builds container images on the cluster, is a paid feature of
   GitOps Manager and is not installed. There is no App to name, no key to
   copy and no runner to name: the install reads the CD App from Secret
   Manager on the runner, as the runner's own identity, and the runner's
   name is fixed. Leave the repository variable `BOOTSTRAP_REPO` unset: the
   create's record is not needed, since the stack file holds the cluster's
   project and location. Then run **install-core-stack** with the cluster's
   name and `cloud: gcp`. Every job is then on the runner but one: it
   installs every component and deploys the example app last, whose image
   is built on GitHub's own runner into a file, which the runner pushes to
   your Artifact Registry and deploys through Argo CD, reading Argo CD's
   password from Secret Manager.
9. **DNS and the VPN**: forward the zone to the resolver, connect, and open
   what the install's summary lists.

**Changing shared services later** (a new runner image, another size, a
switch turned on): edit the file, commit, and run the **shared-services**
workflow, or the script again from your machine. Both start the same build.
A change to the runner replaces the runner the workflow's job is on: the job
is then lost and shows as failed, while the build carries on to its end. Its
log is in the bucket (`gs://<bucket>/shared-services/runs/`), and a second
run finds nothing left to change.

An apply only adds and changes. When its plan would delete or replace
anything (a changed `cidr` replaces the subnet), it is refused before it is
applied, listing what; run it again with `force` (the script: `--force`) if
that is what you mean.

Each Terraform unit has its own state in the create's bucket:
`gs://<bucket>/shared-services/`, `.../environments/<environment>/dns/` and
`.../lets-encrypt/`, and each cluster's stages under
`.../projects/<project>/clusters/<cluster>/`.

### The identities

Nothing on GitHub holds a credential for Google Cloud, and nothing on GitHub
may sign in to it: there is no workload identity pool. Three service
accounts, in the shared services project, do the work, each inside Google
Cloud:

| Service account | What runs as it | Holds | In the state bucket |
|---|---|---|---|
| `gom-shared-services` | The Cloud Build build that makes shared services (`scripts/shared-services.sh` starts it) | `roles/compute.networkAdmin` and `roles/dns.admin` in the network project; `roles/run.admin`, `roles/cloudscheduler.admin` and `roles/logging.logWriter` in the shared services project; it may deploy as `gom-runner` and `gom-lets-encrypt` | only under `shared-services/` (its state, the build's source, log and record) |
| `gom-lets-encrypt` | The certificate job (Cloud Run), started by the **lets-encrypt** workflow and every week by Cloud Scheduler | In each environment project (`ENVIRONMENT_PROJECTS`, default `CLUSTER_PROJECTS`) a custom role, `gomEnvironmentCertsDns`: read zones, and read and write record sets (the DNS-01 challenge); it cannot make or delete a zone. In the shared services project `roles/secretmanager.admin`, only on secrets named `gkemanagerzones-<prefix>-dns-zone-certs` | only under `environments/<environment>/lets-encrypt/` (this state holds the certificate's private key), and its own script under `lets-encrypt/source/`, to read |
| `gom-runner` | The runner, and so every workflow that runs on it | below | all of it |

**One runner, broad rights.** This is the open source try-out: every
workflow on the runner acts as `gom-runner`, the destroy of a cluster
included, and what stands between a workflow and a deleted cluster is typing
the cluster's name twice. GitOps Manager's subscription is the restricted
design: an identity for each workflow, and roles that name each action.

`setup.sh` makes the first two with `ENVIRONMENTS=1` and the third with
`RUNNER=1`. From before 24 Dec 2026 and no longer made or used: the workload
identity pool `gom-github`, and the service accounts
`gom-environment-network`, `gom-environment-dns` and `gom-environment-certs`.
Delete them by hand if you have them.

**The runner's identity** is broad. The create, the environment's DNS, the
core stack's install and the example app all run on the one runner, so
`gom-runner` holds what all of them need: in each cluster project Kubernetes
Engine Admin, Service Account Admin and User, and Project IAM Admin (it
makes no roles: `setup.sh` made Config Connector's two); in each environment
project DNS Administrator; in the shared services project Secret Manager
Admin, Project IAM Admin, Artifact Registry Writer, Parameter Manager
Parameter Viewer (the settings), and what it takes to start the certificate
job and a shared services build (Cloud Run Jobs Executor With Overrides and
Viewer, Cloud Build Editor, Service Usage Consumer, and acting as
`gom-shared-services`); in the network project Compute Network Admin,
Network User and DNS Administrator; and the whole state bucket. **Any
workflow in the GitHub organization that asks for the runner's labels runs
as it**, and because it can read every secret in the shared services
project, a job on it could read the runner App's own key, and the CD App's
and the record App's, which the workflows read there on purpose. That is the
price of one runner for a try-out. GitOps Manager's own runners (the
subscription) split this up and scale.

With `NETWORK_PROJECT` apart from the other projects, `setup.sh` also makes
it a Shared VPC host and attaches the shared services and cluster projects.
Nobody is given the use of the whole network:

- GKE's service agent of each cluster project gets Host Service Agent User
  there (Google asks for it at project level) and a custom role,
  `gomGkeFirewall`, with only the firewall-rule permissions Google's Shared
  VPC page lists, in place of Compute Security Admin;
- Compute Network User is given per subnet, when the subnet is made: on a
  cluster's subnet to that cluster project's GKE and Google APIs service
  agents (the create, stage `0-network`), and on the shared services subnet
  to Cloud Run's service agent (shared services).

If GKE is refused a firewall permission (creating a cluster, or a Service's
load balancer), the error names it. Add it to `gomGkeFirewall` in `setup.sh`
and tell us, or open a pull request.

A subnet you made yourself (`network.create` false) is not touched: give
those agents Compute Network User on it.

### Secret names

Secret Manager has no folders, so a name's first word says whose a secret
is, as the two paths do on AWS:

| Name starts with | On AWS | What | Who reads it |
|---|---|---|---|
| `gkemanager-` | `/EKSManager/` | what the core stack reads: the CD repo's App (`gkemanager-global-cd-repo-secret`), the runner set's App (`gkemanager-global-arc-global-arc-runner-<org>`), a cluster's Argo CD admin password (`gkemanager-<cluster>-argocd-admin-secret`), Headlamp's sign-in (`gkemanager-global-headlamp-oidc`) | every cluster's External Secrets; the runner |
| `gkemanagerzones-` | `/EKSManagerZones/` | a zone's certificate, `gkemanagerzones-<zone_prefix>-dns-zone-certs` | the External Secrets of clusters in that zone; the certificate job |
| `gom-` | | the bootstrap's own: `gom-runner-github-app`, `gom-record-github-app` | the runner only |

A cluster's External Secrets is granted Secret Manager Secret Accessor on
the shared services project **with a condition** (`3-platform`): the names
that start with `gkemanager-`, and its own zone's certificate. It cannot
read the bootstrap's own secrets, another zone's certificate, or anything
else you keep in that project. A secret of your own that an ExternalSecret
should read is therefore named `gkemanager-<name>` too. The condition
allows reading a secret by name, not listing the project's secrets.

### DNS

Two different jobs, for the two zones of the same name.

**1. Delegate the public zone.** The public zone exists so Let's Encrypt can
check you own the name, and for nothing else: no address of the cluster is
written to it. The stack file's `dns_zone_type` stays `private` (the default)
when you use Let's Encrypt; core-stack's install refuses `public` on Google
Cloud. The load balancer is internal, so with `public` its private addresses
would go into the public zone, and everything inside the network, the runner
too, would still be answered by the private zone, which would not have them. `environment-dns` prints its four name servers. In
the zone that holds your domain (`acme.com`: at your registrar, or wherever
its DNS is hosted), add an `NS` record set named `dev.gcp` with those four
servers as its values. This is a delegation: it hands the name
`dev.gcp.acme.com` and everything under it to Cloud DNS. Check it from
anywhere:

```bash
dig +short NS dev.gcp.acme.com
```

**2. Forward the private zone.** The cluster's addresses are private, and
they are in the private zone, which only the network itself can see. The
resolver is the door: `shared-services` records its address
(`shared-services/shared-services.outputs.json`, `resolver.addresses`; also
in the run's summary), and it answers any query that reaches it over your
VPN with what the network sees. So on the DNS server your machines use,
**forward `gcp.acme.com` to that address** (`10.80.0.2` below; use
yours). Outside the VPN the public zone answers, and it holds nothing but
the certificate's challenge records, so the cluster's names simply do not
resolve there. That is the split: same name, private answers inside, public
answers outside.

The address is reachable only from networks connected to the VPC by VPN or
Interconnect, and your VPN must route the shared services subnet
(`10.80.0.0/24`).

The Windows commands are the ones that work on a domain controller that
hosts the company's zone (proven against another cloud's resolver; not yet
against Google's). The rest have not been run by us; they are each product's
documented way to forward one zone.

Forward the cloud's whole name, `gcp.acme.com`, once: every environment's
private zone is below it (`dev.gcp.acme.com`, `prod.gcp.acme.com`), the one
network sees them all, and the one resolver answers for them. A new
environment then needs nothing on your DNS server.

*Windows DNS Server.* If the server does **not** host `acme.com` itself, one
conditional forwarder is all:

```powershell
Add-DnsServerConditionalForwarderZone -Name gcp.acme.com -MasterServers 10.80.0.2 -ReplicationScope Forest -ComputerName dc01
```

If the server **does** host `acme.com` (the usual case with Active
Directory, where the internal zone has the company's own name), it rejects
that forwarder as it stands. Microsoft's rule: a conditional forwarder for a
name inside a zone the server hosts must sit at or below a delegation in
that zone. So it is three things, in this order, once for the cloud:
**delegate** the child name, add its **NS record** (the namespace
`gcp.acme.com` as a zone cut in your internal zone), and **then** add the
conditional forwarder at that same name. `dc01` is the domain controller,
`10.80.0.2` the resolver's address, and `gcp-private-dns.acme.com` a name
you give the resolver:

```powershell
# 1. Delegate the subdomain
Add-DnsServerZoneDelegation -Name acme.com -ChildZoneName gcp -NameServer gcp-private-dns.acme.com -IPAddress 10.80.0.2 -ComputerName dc01
# 2. Add the NS record (if step 1 already created it, this reports that it exists, which is fine)
Add-DnsServerResourceRecord -NS -ZoneName acme.com -Name gcp -NameServer gcp-private-dns.acme.com -ComputerName dc01
# 3. Add the conditional forwarder
Add-DnsServerConditionalForwarderZone -Name gcp.acme.com -MasterServers 10.80.0.2 -ReplicationScope Forest -ComputerName dc01
# Check, from a machine that uses this server.
Resolve-DnsName argocd.dev.gcp.acme.com
```

If names do not resolve, test the resolver directly
(`Resolve-DnsName argocd.dev.gcp.acme.com -Server 10.80.0.2`) to tell a
routing problem from a DNS server one.

*BIND.* A forward zone; and when the same server is authoritative for
`acme.com`, also a delegation of the child name in that zone's file, or the
authoritative zone answers first:

```
zone "gcp.acme.com" {
    type forward;
    forward only;
    forwarders { 10.80.0.2; };
};
```

```
; in the acme.com zone file, when this server hosts it
gcp             IN NS  gcp-private-dns.acme.com.
gcp-private-dns IN A   10.80.0.2
```

*Unbound*, and *dnsmasq*:

```
forward-zone:
    name: "gcp.acme.com."
    forward-addr: 10.80.0.2
```

```
server=/gcp.acme.com/10.80.0.2
```

A validating Unbound also needs `domain-insecure: "gcp.acme.com."`: a
private zone is not signed.

*One machine, no DNS server of your own.* Tell the machine itself to send
that one name to the resolver:

```bash
# macOS
sudo mkdir -p /etc/resolver && echo "nameserver 10.80.0.2" | sudo tee /etc/resolver/gcp.acme.com
# Linux with systemd-resolved, on the VPN's interface
sudo resolvectl dns <vpn-interface> 10.80.0.2 && sudo resolvectl domain <vpn-interface> '~gcp.acme.com'
```

```powershell
# Windows
Add-DnsClientNrptRule -Namespace ".gcp.acme.com" -NameServers "10.80.0.2"
```

Many VPN clients have a setting for exactly this ("split DNS", "match
domains"): the zone, and the resolver's address.

The resolver is an on/off switch (`resolver.create`), on in the example.
Off, nothing outside the network resolves the private zone; the runner still
does, being on the network.

### Let's Encrypt

Each environment gets `*.<name>.gcp.<domain>`, issued by DNS-01 against the
environment's public zone and stored in the shared services project's Secret
Manager as `gkemanagerzones-<name>-dns-zone-certs` (`tls.crt` with the full chain,
`tls.key`, `ca.crt`), which core-stack's zone certificate ExternalSecrets
read. It is the Google Cloud port of
[`eksmanager-bootstrap`](https://github.com/gitopsmanager/eksmanager-bootstrap)'s
pipeline (`terraform/lets-encrypt`), built as it is on AWS and Azure: the
work is done inside the cloud, by the certificate job that shared services
make (`lets_encrypt.create`; a Cloud Run job, as `gom-lets-encrypt`), and
the **lets-encrypt** workflow only starts it. Each environment has its own
state (`.../environments/<environment>/lets-encrypt/`, which holds the
private key). The setting `LETS_ENCRYPT_EMAIL` must be a real, monitored
address.

**Without the certificate job** (`lets_encrypt` left out, or
`"create": false`), or before its first run for an environment, nothing
makes that certificate, and the core stack cannot install without one:
Traefik and every web UI read it. Store one of your own, from any authority
or self-signed for a try-out, before you run **install-core-stack**. It is
one secret in the shared services project, named
`gkemanagerzones-<zone_prefix>-dns-zone-certs` after the stack file's `zone_prefix`, holding
one JSON object with three PEM texts: `{"tls.crt": "...", "tls.key": "...",
"ca.crt": "..."}` (`tls.crt` with the full chain; `ca.crt` the authority
that signed it, or the certificate itself when self-signed). The install
looks for it first and stops, before installing anything, when it is not
there.

`ca.crt` matters with a certificate no public authority signed: the example
app's deploy signs in to Argo CD over HTTPS, and checks Argo CD's certificate
against that `ca.crt` (core-stack `v0.1.0-alpha.19` and later). Your browser
is not given it, and warns at each address until you trust the authority
yourself.

Run the workflow with `staging` on first (the default): Let's Encrypt's
staging certificates chain to an untrusted root, but its rate limits forgive
a mistake, and production allows only 5 certificates a week for the same
name. When the whole path works, run it with `staging` off: the real
certificate replaces the staging one in that run. Leave it off after that.

The job refuses, before anything is issued: a `gkemanagerzones-<name>-dns-zone-certs` it did
not write (a certificate saved by hand is never overwritten); `staging` on
when the secret holds a production certificate; a zone that is not delegated
yet; and an empty state when the secret is already there. The workflow
prints the job's log for the environment and the certificate's expiry.

**Renewal is automatic.** Cloud Scheduler starts the job every week
(`lets_encrypt.schedule`, Mondays at 03:17 UTC unless the file says), for
every environment the workflow has been run for, with what that run asked
for. Let's Encrypt's certificates last 90 days; a run reissues only when
fewer than 30 are left and changes nothing before that. To see how the last
run went: `gcloud storage cat gs://<bucket>/environments/<environment>/lets-encrypt/result.json`
(and `last-run.log` beside it), or the job's executions in the console
(Cloud Run > Jobs). Nothing alerts you when a renewal fails; with a month of
margin, a look now and then is enough for a try-out.

### Teardown

In reverse, and each step refuses when something still depends on it:

1. **The clusters: bootstrap-destroy-cluster**, for each, with `cluster` and
   `confirm` (the cluster's name again). It undoes the create in reverse
   ("Destroying a cluster", below). Try `dry_run` first: it shows what would
   be deleted and what would be kept, and changes nothing.
2. **environment-dns** with `action: destroy`, for each environment. Refused
   while a `clusters/*.json` still uses the zone, or a zone still holds
   records other than its own NS and SOA.
3. **shared-services** with `action: destroy`: the runner, the resolver, the
   NAT and the network. Refused while a `clusters/*.json` is still on the
   network, or an environment's record still holds a private zone. After the
   runner is gone Cloud Run keeps its addresses in the subnet for an hour or
   two, and they cannot be released by hand. The destroy removes everything
   else, says `NOT FINISHED` and what is left (the subnet and the network,
   which cost nothing), and ends without an error: run it again a few hours
   later and it removes the rest. It removes
   the runner its own job is on, so the job is lost while the build carries
   on; or run it from your own machine:
   `bash scripts/shared-services.sh destroy --confirm shared-services`.

A destroy needs `confirm` (the environment's name again, or
`shared-services`), removes only what its unit made (an existing network or
zone the file names is never touched), and takes its part out of the record.
`force` goes on in spite of a refusal: for DNS it first deletes the records
left in the zones. `dry_run` shows the destroy plan. The certificate's
secret is kept (`prevent_destroy`): delete it by hand if you mean to.
Afterwards remove the NS records from the parent zone.

#### Destroying a cluster

**bootstrap-destroy-cluster** deletes a cluster the create made, and what
was made for it. It is for this try-out; GitOps Manager's GUI does not start
it. Nothing is asked again once it runs, and none of it can be undone.

| Input | |
|---|---|
| `cluster` | The cluster's name: `clusters/<cluster>.json` |
| `confirm` | The name again. Anything else, and the run stops before it plans anything |
| `delete_retained_disks` | Off: disks behind volumes with reclaim policy Retain are kept and listed. On: they are deleted too |
| `dry_run` | Shows what would be deleted and kept, the DNS records, and each stage's destroy plan; changes nothing |

In this order:

1. **Inside the cluster**, while it is still there. Argo CD's application
   controller is stopped, so nothing deleted is put back from the CD repo.
   Every Service of type LoadBalancer is deleted, and its load balancer with
   it. Every namespace that holds a volume claim is deleted with all that is
   in it (a claim comes back while what uses it is still running), and the
   claims' disks with them. The run waits, up to 20 minutes, until they are
   gone, and stops without deleting the cluster if they are not.
2. **`3-platform`'s part in Google Cloud**: the two Workload Identity grants
   and the cluster's Argo CD admin password in Secret Manager.
3. **Config Connector's identity** (`cnrm-<cluster>` and its grants).
4. **The cluster**: deletion protection off, then the cluster with every node
   pool, the node service account and its grants.
5. **The DNS records** external-dns on this cluster made in the cluster's
   zone: those whose ownership record names this cluster. Another cluster's
   records on the same zone, and records made by hand, are left.
6. **The cluster's own subnet**, when the create made it.
7. **The states** in the bucket, and `clusters/<cluster>.json` and its record
   in this repo. The name can be used again.

**Disks that are kept.** A volume of the class `default-retain` (the
Elasticsearch volumes ask for it) keeps its disk when its claim goes, and
when the cluster goes: that is what Retain means. The run's summary lists
each kept disk with its size and the `gcloud compute disks delete` command
for it. They cost money until you delete them. With `delete_retained_disks`
the run deletes them itself, by setting each such volume to Delete before its
claim goes.

**Not touched**, and named in the summary: the cluster's folder in the CD
repo, `stacks/<cluster>.json` in the core-stack repo, the service accounts
Config Connector made for workloads (`gom-*`), and every secret but the Argo
CD admin password.

Safe to run again after a failure. A cluster already deleted by hand is not
an error: what is gone is skipped and the rest is removed.

#### Removing what `setup.sh` made

Last, and only when you are done with the try-out or are moving to GitOps
Manager's subscription (which is set up again from clean, not on top of
this):

```bash
SHARED_PROJECT=... REGION=... CLUSTER_PROJECTS="..." bash setup.sh --destroy
```

with the same environment `setup.sh` was run with (`NETWORK_PROJECT`,
`ENVIRONMENT_PROJECTS`, `STATE_BUCKET` and `REPOSITORY` too, when they were
set then). It:

- **refuses while anything made with the setup is left**: it reads every
  Terraform state in the bucket, and stops, changing nothing, when one still
  holds a cluster, an environment's zones or shared services, naming each and
  the step above that removes it. The state is what knows how to remove a
  thing, and the bucket is the last to go. A certificate's state does not
  stop it: there is nothing to destroy for a certificate;
- lists what it will remove and **asks for the shared services project's id**
  (or `--confirm <project id>`);
- removes the three service accounts and every role they hold in the
  projects, the custom roles (`gomCnrmNodePools`, `gomCnrmAppAccounts`,
  `gomEnvironmentCertsDns`, `gomGkeFirewall`), the Artifact Registry
  repository if `setup.sh` made it, the settings, and the state bucket with
  every version in it;
- **keeps the secrets** (the GitHub Apps' keys, the zone certificates)
  unless you add `--delete-secrets`.

It does not touch the APIs that were enabled, the Shared VPC host and its
attached projects, or the service accounts Config Connector made for
workloads. The GitHub Apps are yours to delete, in GitHub. Google Cloud
keeps a deleted custom role for 7 days: running `setup.sh` again in that
time restores it. Safe to run again after a failure. *Not run in Google
Cloud yet.*

### More environments, more projects

A second environment is a second file (`environments/prod.json`, with its
own `network.cidr` and usually its own project) and the same runs with
`environment: prod`. Before it, run `setup.sh` again with the new project
added to `CLUSTER_PROJECTS` (and `ENVIRONMENT_PROJECTS` if you set it): it
enables the APIs there, attaches the project to the network, and grants the
identities and the runner their roles in it. Safe to re-run. Every
environment is in the shared services region.

### Not built

- A VPN.
- Deleting a cluster, and its subnet, by workflow.
- More than one runner, or a runner that scales: one job at a time.
- The same from-nothing path on AWS and Azure. There each environment gets a
  network of its own, peered to shared services, with a NAT in each;
  Google Cloud is the one cloud where a single network can be shared out.
- An alert when a certificate renewal fails.
- Firewall rules: the VPC denies all ingress and GKE adds its own.
- One run for everything.

## Not here yet

- Writing the secrets (`gkemanager-global-cd-repo-secret`, the GitHub App's) into the
  shared services project: the GUI does it on the SaaS; `scripts/create-apps.sh`
  otherwise.
- The cluster monitor on Google Cloud is core-stack's (`terraform/cluster-monitor-gcp`).
