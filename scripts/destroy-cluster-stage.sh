#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# One of a cluster's Terraform states, destroyed (bootstrap-destroy-cluster.yml):
# scripts/run_terraform_stage.sh with the plan turned round, and nothing at
# all when the stage has no state (never created, or destroyed and cleared by
# an earlier run).
#
#   destroy-cluster-stage.sh <stage> <project> <cluster> <state-bucket> <plan|apply> <tfvars>
#
# STAGE_DIR and PLAN_TARGETS pass through to run_terraform_stage.sh.
set -euo pipefail

stage="$1" project="$2" cluster="$3" bucket="$4" mode="$5" tfvars="$6"
here=$(cd "$(dirname "$0")" && pwd)
key="projects/$project/clusters/$cluster/$stage"

if ! gcloud storage ls "gs://$bucket/$key/default.tfstate" >/dev/null 2>&1; then
  echo "$stage: no state (gs://$bucket/$key/): nothing to destroy"
  exit 0
fi
export PLAN_DESTROY=1
bash "$here/run_terraform_stage.sh" "$stage" "$project" "$cluster" "$bucket" "$mode" "$tfvars"
