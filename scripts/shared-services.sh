#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# Shared services, from nothing: the one network, its Cloud NAT, its inbound
# DNS resolver, the one GitHub Actions runner and the certificate job
# (terraform/shared-services), as shared-services/shared-services.json asks
# for them. This is the start button: the work itself runs inside Google
# Cloud, as a Cloud Build build (scripts/shared-services-run.sh), so nothing
# of it depends on a runner that does not exist yet, or on the one it is
# about to change.
#
#   bash scripts/shared-services.sh plan
#   bash scripts/shared-services.sh apply [--force]
#   bash scripts/shared-services.sh destroy --confirm shared-services [--force] [--plan]
#
# Three callers, one script: setup.sh (the first time, on your own machine),
# the shared-services workflow (later changes, on the runner), and you.
#
#   plan      what an apply would change; changes nothing
#   apply     create or update. Only adds and changes: a plan that would
#             delete or replace anything (a changed cidr replaces the subnet)
#             is refused before it is applied, unless --force
#   destroy   remove what this made, and only that. Refused, before anything
#             is planned, when a clusters/*.json is still on the network or an
#             environment's record still holds a private zone, unless --force.
#             --plan: only plan the removal
#
# What it does:
#   1. validates shared-services/shared-services.json, and every environment
#      file against it
#   2. reads the settings (scripts/settings.sh: the parameter
#      gom-bootstrap-settings, which setup.sh writes)
#   3. with runner.create: gets the runner's two scripts from core-stack at
#      CORE_STACK_REF (terraform/runners-scripts)
#   4. with lets_encrypt.create: uploads the certificate job's script and its
#      Terraform to gs://<state bucket>/lets-encrypt/source/
#   5. starts the build, as the service account gom-shared-services (setup.sh
#      makes it: networks, routers, NATs and DNS policies in the network
#      project; Cloud Run and Cloud Scheduler in the shared services project;
#      the state under shared-services/, nothing else), and waits for it
#   6. prints the build's log, and what was made
#      (gs://<state bucket>/shared-services/shared-services.outputs.json)
#
# The build goes on when this script is stopped, or when the runner it runs
# on is replaced by the very change it started: the last line it prints says
# how to look at it.
#
# Environment (all optional):
#   CORE_STACK_DIR    a checkout of core-stack to take the runner's scripts
#                     from, in place of downloading them
#   CORE_STACK_TOKEN  a GitHub token, when CORE_STACK_REPO is private
#   a setting's own name (CORE_STACK_REF, RUNNER_IMAGE, ...): used in place of
#                     the stored one, for this run
#
# What you need: Python 3.11 or newer, the gcloud command line (signed in, or
# the runner's identity), and curl.
set -euo pipefail

usage() { sed -n '5,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

action="${1:-}"; shift || true
force=false plan_only=false confirm=""
while [ $# -gt 0 ]; do
  case "$1" in
    --force) force=true ;;
    --plan) plan_only=true ;;
    --confirm) confirm="${2:-}"; shift ;;
    *) echo "error: unknown argument $1" >&2; usage ;;
  esac
  shift
done
case "$action" in
  plan) mode=plan; action=apply ;;
  apply) mode=apply ;;
  destroy)
    mode=apply; [ "$plan_only" != true ] || mode=plan
    [ "$mode" = plan ] || [ "$confirm" = shared-services ] ||
      { echo "error: to destroy, add --confirm shared-services" >&2; exit 2; } ;;
  *) usage ;;
esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$here/.."
# shellcheck source=scripts/find-python.sh
source "$here/find-python.sh"
find_python || { echo "error: $PYTHON_PROBLEM" >&2; exit 1; }
for tool in gcloud curl; do
  command -v "$tool" >/dev/null 2>&1 || { echo "error: $tool is not on the PATH" >&2; exit 1; }
done
[ -f shared-services/shared-services.json ] ||
  { echo "error: no shared-services/shared-services.json (copy shared-services/examples/example.json)" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
say() { printf '\n== %s\n' "$*"; }

# value <file> <name>: a NAME=VALUE line's value.
value() { sed -n "s/^$2=//p" "$1" | tail -1; }

say "The shared services file"
GITHUB_OUTPUT="$work/validate.out" python3 scripts/environment.py shared-validate
project=$(value "$work/validate.out" project)
runner=$(value "$work/validate.out" runner)
lets_encrypt=$(value "$work/validate.out" lets_encrypt)

if [ "$action" = destroy ]; then
  say "Nothing depends on it"
  guard=()
  [ "$force" != true ] || guard=(--force)
  python3 scripts/environment.py shared-guard "${guard[@]}"
fi

say "Settings"
# A setting named in the environment wins over the stored one.
overrides=$(python3 -c 'import json, os, sys
sys.path.insert(0, "scripts")
import settings
print(json.dumps({k: os.environ[k] for k in settings.KEYS if os.environ.get(k)}))')
need=CREATE_CLUSTER_STATE_BUCKET,SHARED_SERVICES_SERVICE_ACCOUNT
[ "$runner" != true ] || need="$need,RUNNER_IMAGE,RUNNER_SERVICE_ACCOUNT,CORE_STACK_REF"
[ "$lets_encrypt" != true ] || need="$need,RUNNER_IMAGE,LETS_ENCRYPT_SERVICE_ACCOUNT"
python3 scripts/settings.py read --project "$project" --overrides "$overrides" --require "$need" > "$work/settings.env"
bucket=$(value "$work/settings.env" STATE_BUCKET)
build_sa=$(value "$work/settings.env" SHARED_SERVICES_SERVICE_ACCOUNT)
core_stack_ref=$(value "$work/settings.env" CORE_STACK_REF)
core_stack_repo=$(value "$work/settings.env" CORE_STACK_REPO)
echo "state bucket gs://$bucket, build as $build_sa"

stage="$work/source"
mkdir -p "$stage"
python3 scripts/stage_source.py "$stage" scripts terraform/shared-services shared-services environments clusters

# The runner's two scripts are core-stack's, at the release this repo is
# pinned to. Also for a destroy: Terraform reads them to plan.
if [ "$runner" = true ]; then
  say "The runner's scripts (core-stack $core_stack_ref)"
  mkdir -p "$stage/runner-scripts"
  for f in register.sh run-runner.sh; do
    if [ -n "${CORE_STACK_DIR:-}" ]; then
      [ -f "$CORE_STACK_DIR/terraform/runners-scripts/$f" ] ||
        { echo "error: $CORE_STACK_DIR has no terraform/runners-scripts/$f" >&2; exit 1; }
      tr -d '\r' < "$CORE_STACK_DIR/terraform/runners-scripts/$f" > "$stage/runner-scripts/$f"
      echo "$f: from $CORE_STACK_DIR"
    else
      url="https://raw.githubusercontent.com/$core_stack_repo/$core_stack_ref/terraform/runners-scripts/$f"
      # The token, when there is one, goes to curl on stdin, not on a command line.
      if [ -n "${CORE_STACK_TOKEN:-}" ]; then
        printf 'header = "Authorization: Bearer %s"\n' "$CORE_STACK_TOKEN" |
          curl --fail --silent --show-error --location --config - --output "$stage/runner-scripts/$f" "$url" || got=no
      else
        curl --fail --silent --show-error --location --output "$stage/runner-scripts/$f" "$url" || got=no
      fi
      if [ "${got:-}" = no ] || [ ! -s "$stage/runner-scripts/$f" ]; then
        echo "error: could not get $url. The runner needs a core-stack release that carries the runner's scripts (v0.1.0-alpha.9 or later): set CORE_STACK_REF to one (bash scripts/settings.sh write --project $project --set CORE_STACK_REF=<tag>). A private core-stack repo needs CORE_STACK_TOKEN, or CORE_STACK_DIR." >&2
        exit 1
      fi
      echo "$f: from $core_stack_repo at $core_stack_ref"
    fi
  done
fi

# The certificate job runs what is in the bucket, not what is in its
# definition: a change to its script needs this upload and no new job.
if [ "$lets_encrypt" = true ] && [ "$action" = apply ] && [ "$mode" = apply ]; then
  say "The certificate job's source"
  python3 scripts/stage_source.py "$work/lets-encrypt" scripts/lets-encrypt-job.sh scripts/install_terraform.sh \
    scripts/terraform_version_guard.sh terraform/lets-encrypt
  # By relative path: Git Bash on Windows rewrites no path that holds a *.
  ( cd "$work/lets-encrypt" && gcloud storage cp --recursive --quiet scripts terraform "gs://$bucket/lets-encrypt/source/" >/dev/null )
  echo "uploaded to gs://$bucket/lets-encrypt/source/"
fi

run_id="$(date -u +%Y%m%dt%H%M%S)-$action-$mode"
python3 - "$work/settings.env" "$stage/run.json" "$action" "$mode" "$force" "$run_id" <<'PY'
import json, sys
settings = dict(line.rstrip("\n").split("=", 1) for line in open(sys.argv[1], encoding="utf-8") if "=" in line)
json.dump({
    "action": sys.argv[3], "mode": sys.argv[4], "force": sys.argv[5] == "true", "run_id": sys.argv[6],
    "state_bucket": settings["STATE_BUCKET"],
    "runtime": {
        "cost_label_name": settings.get("COST_LABEL_NAME", ""),
        "cost_label_value": settings.get("COST_LABEL_VALUE", ""),
        "runner_image": settings.get("RUNNER_IMAGE", ""),
        "runner_service_account": settings.get("RUNNER_SERVICE_ACCOUNT", ""),
        "lets_encrypt_service_account": settings.get("LETS_ENCRYPT_SERVICE_ACCOUNT", ""),
        "state_bucket": settings["STATE_BUCKET"],
    },
}, open(sys.argv[2], "w", encoding="utf-8", newline="\n"), indent=2)
PY

# The build: one step, in Google's Cloud SDK image. Its log goes to Cloud
# Logging (a build that runs as a service account of its own must say where),
# and the step keeps a copy in the state bucket, which is what is printed here.
cat > "$stage/cloudbuild.yaml" <<'YAML'
steps:
  - name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    args: ["scripts/shared-services-run.sh"]
timeout: 3600s
options:
  logging: CLOUD_LOGGING_ONLY
YAML
: > "$stage/.gcloudignore"

say "Cloud Build ($action, $mode)"
build=$(gcloud builds submit "$stage" --project "$project" --config "$stage/cloudbuild.yaml" \
  --service-account "projects/$project/serviceAccounts/$build_sa" \
  --gcs-source-staging-dir "gs://$bucket/shared-services/source" \
  --async --format 'value(id)')
[ -n "$build" ] || { echo "error: Cloud Build started no build" >&2; exit 1; }
log="gs://$bucket/shared-services/runs/$run_id.log"
echo "build $build started. It goes on if this is stopped; to look at it:"
echo "  gcloud builds describe $build --project $project --format 'value(status,logUrl)'"
echo "  gcloud storage cat $log"

status=""
last=""
while :; do
  status=$(gcloud builds describe "$build" --project "$project" --format 'value(status)' 2>/dev/null || true)
  [ "$status" = "$last" ] || { echo "$(date -u +%H:%M:%S) ${status:-(no answer)}"; last="$status"; }
  case "$status" in SUCCESS|FAILURE|INTERNAL_ERROR|TIMEOUT|CANCELLED|EXPIRED) break ;; esac
  sleep 10
done

say "The build's log"
gcloud storage cat "$log" 2>/dev/null ||
  echo "(no log in $log: the build ended before its step began. gcloud builds describe $build --project $project)"

if [ "$status" != SUCCESS ]; then
  echo
  echo "error: the build ended as $status" >&2
  exit 1
fi

if [ "$mode" = apply ] && [ "$action" = apply ]; then
  say "Shared services"
  gcloud storage cat "gs://$bucket/shared-services/shared-services.outputs.json" 2>/dev/null || true
  echo
  if [ "$runner" = true ]; then
    echo "The runner registers itself in the GitHub organization within a few minutes (organization Settings > Actions > Runners)."
  fi
  echo "Next: the environment-dns workflow for each environment, then bootstrap-create-cluster."
fi
