<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
# Terraform

Everything here is Terraform 1.17.1, which each workflow installs on its runner
(`scripts/install_terraform.sh`). `create-cluster/` holds the three stages
(`1-cluster`, `2-nodepools`, `3-platform`), each with its own state in GCS and
the same two variables (`cluster`, `runtime`), written by
`scripts/create_cluster.py prepare`. `cluster-identities/cnrm` is Config
Connector's identity, a fourth state (`identity-cnrm`) run by the create after
`1-cluster` and by `bootstrap-cluster-identities.yml`, with the same two
variables. `create-cluster/4-handover` describes the hand-over from the
bootstrap pool to Config Connector's pools (not built yet).

`runtime.dns_project`, where `3-platform` grants external-dns its role, is
the workflow's (the repository variable `DNS_PROJECT`, default
`SECRETS_PROJECT`) unless the cluster file names its own with the optional
`dns_project`; the `cluster` variable is the same either way.

Opt-in, and apart from the create (the main README, "Environments: network
and DNS from nothing"): `environment/network` (a VPC, its subnet with GKE's
secondary ranges, a Cloud NAT) and `environment/dns` (the public and private
Cloud DNS zones), each its own state per environment
(`environments/<name>/network`, `environments/<name>/dns` in the same bucket),
with the variables `environment` and `runtime` written by
`scripts/environment.py tfvars`. They run through
`scripts/run_terraform_stage.sh` with two switches of its own that the create
never sets: `STATE_KEY` (the state's prefix) and `PLAN_DESTROY=1` (the plan is
a destroy). And `lets-encrypt` (the zone's wildcard
certificate into Secret Manager, state `environments/<name>/lets-encrypt`),
the port of eksmanager-bootstrap's module of that name.
