#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# Shared services: the work, inside a Cloud Build build that
# scripts/shared-services.sh starts. Runs in Google's Cloud SDK image, as the
# service account gom-shared-services, in the folder the start button staged:
# this repo's scripts, terraform/shared-services, the shared services,
# environment and cluster files, the runner's two scripts (runner-scripts/)
# and run.json (what was asked for, and the settings it needs).
#
#   validate the shared services file
#   -> terraform/shared-services, its own state (gs://<bucket>/shared-services/)
#   -> list the resolver's addresses
#   -> record it (gs://<bucket>/shared-services/shared-services.outputs.json)
#
# Everything it prints is also kept in
# gs://<bucket>/shared-services/runs/<run id>.log, which the start button
# prints when the build is over.
set -uo pipefail

export RUNNER_TEMP=/tmp
export TF_IN_AUTOMATION=1
TF_PIN=1.17.1   # must match the workflows' pin

# google-cloud-cli:slim omits python3 on PATH; locate bundled Python (e.g. bundledpythonunix/bin/python3.14).
if ! command -v python3 >/dev/null 2>&1; then
  for py in "${CLOUDSDK_PYTHON:-}" /usr/lib/google-cloud-sdk/platform/bundledpythonunix/bin/python3 /usr/lib/google-cloud-sdk/platform/bundledpython*/bin/python3.[0-9]* /usr/lib/google-cloud-sdk/platform/bundledpython/bin/python3; do
    case "$py" in *-config) continue ;; esac
    if [ -n "$py" ] && [ -x "$py" ]; then
      mkdir -p /tmp/py-bin
      ln -sf "$py" /tmp/py-bin/python3
      export PATH="/tmp/py-bin:$PATH"
      break
    fi
  done
fi
echo "python3: $(command -v python3 || echo MISSING) ($(python3 --version 2>&1 || true))"

field() { python3 -c 'import json, sys
v = json.load(open("run.json"))[sys.argv[1]]
print(str(v).lower() if isinstance(v, bool) else v)' "$1"; }

bucket=$(field state_bucket) || { echo "ERROR: no run.json in the build's source"; exit 1; }
run_id=$(field run_id)
action=$(field action)
mode=$(field mode)
force=$(field force)

log=/tmp/shared-services.log
exec > >(tee "$log") 2>&1
finish() {
  rc=$?
  echo
  echo "exit code $rc"
  sleep 1   # tee's last write
  gcloud storage cp --quiet "$log" "gs://$bucket/shared-services/runs/$run_id.log" >/dev/null 2>&1 || true
  exit "$rc"
}
trap finish EXIT
set -e

echo "Shared services: $action ($mode)$([ "$force" != true ] || echo ', force')"
python3 scripts/environment.py shared-validate | tee /tmp/validate.txt
GITHUB_OUTPUT=/tmp/validate.out python3 scripts/environment.py shared-validate >/dev/null
value() { sed -n "s/^$1=//p" /tmp/validate.out | tail -1; }
project=$(value project)
network_project=$(value network_project)
subnetwork=$(value subnetwork)
resolver=$(value resolver)
runner=$(value runner)

scripts_dir=""
[ "$runner" != true ] || scripts_dir="$PWD/runner-scripts"
runtime=$(RUNNER_SCRIPTS_DIR="$scripts_dir" python3 -c 'import json, os
runtime = json.load(open("run.json"))["runtime"]
runtime["runner_scripts_dir"] = os.environ["RUNNER_SCRIPTS_DIR"]
print(json.dumps(runtime))')
python3 scripts/environment.py shared-tfvars --runtime "$runtime"

bash scripts/install_terraform.sh "$TF_PIN" >/dev/null
export PATH="$RUNNER_TEMP/terraform-$TF_PIN:$PATH"
terraform version | head -1

export STAGE_DIR=terraform/shared-services
export STATE_KEY=shared-services
if [ "$action" = destroy ]; then
  export PLAN_DESTROY=1
elif [ "$force" != true ]; then
  # An apply only adds and changes: a plan that would delete or replace
  # anything is refused, listing what, before it is applied
  # (scripts/plan_guard.py). Run again with --force if it is meant.
  export NO_DESTROY=1
fi
stage_run() {
  bash scripts/run_terraform_stage.sh shared-services "$project" shared-services "$bucket" "$mode" \
    build/environment/shared-services.auto.tfvars.json
}

# How many addresses Cloud Run still holds in the shared services subnet.
# The runner and the certificate job reach the network through it, and Cloud
# Run keeps their addresses for one to two hours after they are gone. They
# cannot be released by hand, and the subnet (and so the network) cannot be
# deleted while one is there.
held_by_cloud_run() {
  gcloud compute addresses list --project "$network_project" \
    --filter 'purpose = "SERVERLESS"' --format json 2>/dev/null |
    python3 -c 'import json, sys
try:
    found = json.load(sys.stdin)
except ValueError:
    found = []
print(len([a for a in found if str(a.get("subnetwork", "")).endswith("/subnetworks/" + sys.argv[1])]))' "$subnetwork"
}

if [ "$action" = destroy ] && [ "$mode" = apply ]; then
  # A failed pass is not reported as an error by the stage itself: whether
  # it is one is decided here, by what Cloud Run still holds.
  if ! APPLY_FAILURE_PLAIN=1 stage_run; then
    held=$(held_by_cloud_run) || held=0
    if [ "${held:-0}" = 0 ]; then
      echo "::error::shared-services: the destroy failed"
      echo "ERROR: the destroy failed. What Terraform said is above."
      exit 1
    fi
    echo
    echo "Cloud Run still holds $held address(es) in the subnet $subnetwork, so the subnet could not be deleted yet."
    echo "Going on with everything else."
    # Terraform starts nothing new after a failure: a second pass removes
    # whatever the first did not get to.
    APPLY_FAILURE_PLAIN=1 stage_run || true
    held=$(held_by_cloud_run) || held=0
    if [ "${held:-0}" != 0 ]; then
      echo
      echo "NOT FINISHED: everything was removed but the subnet $subnetwork and what needs it (the network)."
      echo "Cloud Run keeps the addresses of the runner and the certificate job in that subnet for one to two"
      echo "hours after they are gone, and they cannot be released by hand. Nothing that is left is charged for."
      echo "Run the same destroy again in a few hours: it removes the rest. To see whether they are gone:"
      echo "  gcloud compute addresses list --project $network_project --filter purpose=SERVERLESS"
      exit 0
    fi
    # Released in the meantime: one more pass finishes it, or fails for a
    # reason of its own.
    stage_run
  fi
else
  stage_run
fi

[ "$mode" = apply ] || { echo "Planned only: nothing changed."; exit 0; }

record="gs://$bucket/shared-services/shared-services.outputs.json"
if [ "$action" = destroy ]; then
  # The record is of what was made: nothing is, any more.
  gcloud storage rm --quiet "$record" >/dev/null 2>&1 || true
  echo "Destroyed shared services."
  exit 0
fi

# Google reserves the resolver's addresses itself, one in each subnet of the
# network; Terraform cannot read them. The one in the shared services subnet
# is recorded: it stays while clusters and their subnets come and go, and it
# answers for the whole network.
args=()
if [ "$resolver" = true ]; then
  found=0
  # It can take a moment after the policy is made.
  for _ in $(seq 1 12); do
    gcloud compute addresses list --project "$network_project" \
      --filter 'purpose = "DNS_RESOLVER"' --format json > /tmp/resolver.all.json
    found=$(python3 -c 'import json, sys; mine = [a for a in json.load(open(sys.argv[1])) if str(a.get("subnetwork", "")).endswith("/subnetworks/" + sys.argv[3])]; json.dump(mine, open(sys.argv[2], "w")); print(len(mine))' /tmp/resolver.all.json /tmp/resolver.json "$subnetwork")
    [ "$found" = 0 ] || break
    sleep 10
  done
  if [ "$found" = 0 ]; then
    echo "WARNING: no resolver address found in subnet $subnetwork yet. Run this again in a few minutes (it changes nothing else), or list them: gcloud compute addresses list --project $network_project --filter purpose=DNS_RESOLVER"
  else
    args=(--resolver-addresses /tmp/resolver.json)
    echo "The resolver answers at:"
    python3 -c 'import json, sys; [print("    " + a["address"]) for a in json.load(open(sys.argv[1]))]' /tmp/resolver.json
    echo "On the DNS server of the network your VPN comes from, forward each environment's zone (<name>.gcp.<domain>) to it: the README, \"DNS\"."
  fi
fi

python3 scripts/environment.py shared-record \
  --terraform-outputs build/create-cluster/shared-services.outputs.json "${args[@]}"
gcloud storage cp --quiet shared-services/shared-services.outputs.json "$record" >/dev/null
echo "Shared services recorded in $record"
