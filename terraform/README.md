<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
# Terraform

Everything here is Terraform 1.17.1, which each workflow installs on its runner
(`scripts/install_terraform.sh`). `create-cluster/` holds the stages
(`0-network`, `1-cluster`, `2-nodepools`, `3-platform`), each with its own state in GCS and
the same two variables (`cluster`, `runtime`), written by
`scripts/create_cluster.py prepare`. `cluster-identities/cnrm` is Config
Connector's identity, a fourth state (`identity-cnrm`) run by the create after
`1-cluster` and by `bootstrap-cluster-identities.yml`, with the same two
variables. `create-cluster/4-handover` describes the hand-over from the
bootstrap pool to Config Connector's pools (not built yet).

`runtime.dns_project`, where `3-platform` grants external-dns its role, is
the workflow's (the setting `DNS_PROJECT`, default
`SECRETS_PROJECT`) unless the cluster file names its own with the optional
`dns_project`; the `cluster` variable is the same either way.

`0-network` makes the cluster's own subnet in the one network, and only when
the cluster file says `network.create: true`; otherwise it has no resources.

Opt-in, and apart from the create (the main README, "Try it from nothing"):
`shared-services` (the one VPC and its shared services subnet, a Cloud NAT,
inbound DNS forwarding, one GitHub Actions runner as a Cloud Run worker
pool, and the certificate job with its weekly schedule; run inside a Cloud
Build build that `scripts/shared-services.sh` starts; state
`shared-services`, variables `shared` and `runtime` written by
`scripts/environment.py shared-tfvars`) and `environment/dns` (an
environment's public and private Cloud DNS zones, the private one attached to
that network; state `environments/<name>/dns`, variables `environment` and
`runtime` written by `scripts/environment.py tfvars`). They run through
`scripts/run_terraform_stage.sh` with two switches of its own that the create
never sets: `STATE_KEY` (the state's prefix) and `PLAN_DESTROY=1` (the plan is
a destroy). `bootstrap-destroy-cluster.yml` destroys a cluster's states in
reverse through the same script (`scripts/destroy-cluster-stage.sh`), with
`PLAN_DESTROY=1` and, for `3-platform`, `PLAN_TARGETS` (only what the stage
made in Google Cloud: its namespaces are never destroyed, and go with the
cluster). `1-cluster`'s `deletion_protection` variable is true but for that
workflow, which sets it false just before the delete. And `lets-encrypt` (the zone's wildcard certificate into Secret
Manager, state `environments/<name>/lets-encrypt`), the port of
eksmanager-bootstrap's module of that name: the certificate job runs it
(`scripts/lets-encrypt-job.sh`, in Cloud Run), not a workflow.

`environment/network` is retired (a network per environment, the design
before 23 Dec 2026) and its folder is gone.
