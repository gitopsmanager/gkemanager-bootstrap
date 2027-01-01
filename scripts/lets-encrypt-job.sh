#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# The certificate job: issue or renew the Let's Encrypt wildcard certificate
# of one environment's zone, or of every environment that has asked for one.
# It runs inside Google Cloud, as the Cloud Run job shared services makes
# (terraform/shared-services, lets_encrypt.create), in the runner image, as
# the job's own service account. The Google Cloud port of
# aksmanager-bootstrap's scripts/lets-encrypt-job.sh: the job does the work,
# and lets-encrypt.yml only starts it. A Cloud Scheduler job starts it every
# week too, which is the renewal.
#
# Nothing of this script is in the job's definition: the job copies
# gs://<state bucket>/lets-encrypt/source/ to /tmp/gom-lets-encrypt and runs
# this file from there (scripts/shared-services.sh puts it there, with
# terraform/lets-encrypt and the two scripts it calls). A change here needs
# that upload again, and no new job.
#
# Environment:
#   STATE_BUCKET      the state bucket (set on the job)
#   SECRETS_PROJECT   the shared services project (set on the job)
#   ENVIRONMENT       one environment; empty: every environment with a request
#   DRY_RUN           true: plan only; issue and write nothing
#
# What it reads, per environment: the request lets-encrypt.yml wrote,
#   gs://<bucket>/environments/<environment>/lets-encrypt/request.json
#     { "environment", "dns_name", "managed_zone", "zone_project", "secret",
#       "staging": true|false, "tfvars": { what terraform/lets-encrypt reads } }
# (with DRY_RUN, request.dry-run.json when there is one: a dry run's request
# never replaces the one the weekly renewal goes by), and what it writes
# beside it when it is done: result.json
#     { "environment", "status": "ok" | "planned" | "failed", "message",
#       "certificate_expiry", "finished" }
# and last-run.log, what the run printed for that environment.
#
# What a run refuses, before anything is issued or written (as on AWS and
# Azure):
#   - a zone that is not public, or not delegated on the internet yet
#   - a secret gkemanagerzones-<prefix>-dns-zone-certs this pipeline did not write (no label
#     managed-by=terraform): a certificate saved by hand is never overwritten
#   - staging on, when the secret holds a production certificate
#   - an empty state when the secret is there and is the pipeline's: the state
#     was lost, and applying would try to make the secret again
set -uo pipefail

: "${STATE_BUCKET:?STATE_BUCKET is not set on the job}"
: "${SECRETS_PROJECT:?SECRETS_PROJECT is not set on the job}"
ENVIRONMENT="${ENVIRONMENT:-}"
DRY_RUN="${DRY_RUN:-false}"
TF_PIN=1.17.1   # must match the workflows' pin

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
export TF_IN_AUTOMATION=1
export RUNNER_TEMP="${RUNNER_TEMP:-/tmp}"

for tool in gcloud python3 openssl curl; do
  command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: $tool is not in this image"; exit 1; }
done

bash "$here/install_terraform.sh" "$TF_PIN" >/dev/null || { echo "ERROR: could not install Terraform $TF_PIN"; exit 1; }
export PATH="$RUNNER_TEMP/terraform-$TF_PIN:$PATH"
terraform version | head -1

# field <file> <key>: a top-level value of a JSON file ("true"/"false" for a
# boolean, empty for a missing one).
field() {
  python3 -c 'import json, sys
v = json.load(open(sys.argv[1])).get(sys.argv[2], "")
print(str(v).lower() if isinstance(v, bool) else v)' "$1" "$2"
}

# result <environment> <status> <message> [<expiry json file>]
result() {
  local out="$RUNNER_TEMP/result.$1.json"
  python3 -c 'import datetime, json, os, sys
expiry = None
if len(sys.argv) > 5 and os.path.exists(sys.argv[5]):
    try:
        expiry = json.load(open(sys.argv[5]))
    except ValueError:
        expiry = None
json.dump({"environment": sys.argv[1], "status": sys.argv[2], "message": sys.argv[3],
           "certificate_expiry": expiry,
           "finished": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
          open(sys.argv[4], "w"), indent=2)' "$1" "$2" "$3" "$out" "${4:-}"
  gcloud storage cp --quiet "$out" "gs://$STATE_BUCKET/environments/$1/lets-encrypt/result.json" >/dev/null 2>&1 ||
    echo "WARNING: could not write the result for $1 to the state bucket"
}

# one <environment>: the whole run for one environment. Returns 0 when the
# certificate is in order (or, with DRY_RUN, when the plan was made).
one() {
  local env=$1 work request module key
  echo
  echo "================ $env ================"
  [[ "$env" =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]] || { echo "ERROR: not an environment name: $env"; return 1; }
  work="$RUNNER_TEMP/le-$env"
  rm -rf "$work"; mkdir -p "$work"
  request="$work/request.json"
  key="environments/$env/lets-encrypt"

  if [ "$DRY_RUN" = true ] &&
     gcloud storage cp --quiet "gs://$STATE_BUCKET/$key/request.dry-run.json" "$request" >/dev/null 2>&1; then
    echo "dry run: the request is request.dry-run.json"
  elif ! gcloud storage cp --quiet "gs://$STATE_BUCKET/$key/request.json" "$request" >/dev/null 2>"$work/cp.err"; then
    echo "ERROR: no request for $env in gs://$STATE_BUCKET/$key/request.json: run the lets-encrypt workflow for it first. $(tail -1 "$work/cp.err")"
    return 1
  fi
  local dns_name zone zone_project secret staging
  dns_name=$(field "$request" dns_name)
  zone=$(field "$request" managed_zone)
  zone_project=$(field "$request" zone_project)
  secret=$(field "$request" secret)
  staging=$(field "$request" staging)
  [ -n "$dns_name" ] && [ -n "$zone" ] && [ -n "$zone_project" ] && [ -n "$secret" ] ||
    { echo "ERROR: the request for $env is incomplete"; return 1; }
  if [ "$staging" = true ]; then
    echo "NOTE: staging issues from an untrusted root -- browsers warn and gRPC clients fail outright. Correct for proving the path, wrong for anything anyone actually uses."
  fi

  # ---- the zone is delegated. Let's Encrypt resolves the challenge from the
  # internet: until the zone's name servers are added at the registrar or in
  # the parent zone, DNS-01 can only time out, minutes later and saying
  # nothing of why.
  local visibility zone_dns zone_ns seen_ns
  visibility=$(gcloud dns managed-zones describe "$zone" --project "$zone_project" --format 'value(visibility)') ||
    { echo "ERROR: could not read the zone $zone in $zone_project"; return 1; }
  [ "$visibility" = public ] || { echo "ERROR: $zone in $zone_project is not a public zone ($visibility): Let's Encrypt can only see a public one"; return 1; }
  # Asked of a public resolver over HTTPS: the runner image has curl and no
  # dig, and from inside the network the private zone of the same name would
  # answer in the public one's place. The answer's name servers, one a line;
  # no line when the name has none; a failed lookup is not an answer.
  # The lookup's outcome is kept apart from its answer: curl failing is no
  # answer at all (the check is skipped, with a warning), while an answer
  # with Status 2 (SERVFAIL) is an answer: the name cannot be resolved, often
  # because its DNSSEC is broken, and Let's Encrypt would fail the same way.
  local doh_status
  if ! curl -fsS --max-time 20 -o "$work/doh.json" "https://dns.google/resolve?name=${dns_name}&type=NS" 2>/dev/null; then
    doh_status=unreachable
  else
    doh_status=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("Status"))' "$work/doh.json" 2>/dev/null || echo invalid)
  fi
  if [ "$doh_status" = 2 ]; then
    echo "ERROR: dns.google answered SERVFAIL (Status 2) for $dns_name: the name cannot be resolved on the internet, often because its DNSSEC is broken (a DS record at the registrar that does not match the zone, or a missing one). Let's Encrypt would fail the same way. Fix the DNSSEC delegation, or check with: curl -s 'https://dns.google/resolve?name=${dns_name}&type=NS'"
    return 1
  elif [ "$doh_status" != 0 ] && [ "$doh_status" != 3 ]; then
    echo "WARNING: could not ask dns.google for the name servers of $dns_name ($doh_status): its delegation is not checked"
  else
    seen_ns=$(python3 -c 'import json, sys
d = json.load(open(sys.argv[1]))
print("\n".join(sorted(a["data"].lower() for a in d.get("Answer", []) if a.get("type") == 2)))' "$work/doh.json")
    # An existing zone the file names may be a parent of the environment's
    # name: then there is no delegation of that name to check.
    zone_dns=$(gcloud dns managed-zones describe "$zone" --project "$zone_project" --format 'value(dnsName)')
    if [ "${zone_dns%.}" != "$dns_name" ]; then
      echo "WARNING: $zone serves ${zone_dns%.}, not $dns_name itself: its delegation is not checked"
    else
      zone_ns=$(gcloud dns managed-zones describe "$zone" --project "$zone_project" --format 'value(nameServers)' | tr ';' '\n' | tr 'A-Z' 'a-z' | sort)
      seen_ns=$(printf '%s\n' "$seen_ns" | sed '/^$/d' | sort)
      if [ -z "$seen_ns" ]; then
        echo "ERROR: $dns_name has no NS records on the internet yet. Add the zone's name servers at the registrar or in the parent zone (environment-dns.yml printed them), wait for them to resolve, and run again:"
        echo "$zone_ns"
        return 1
      fi
      if [ "$seen_ns" != "$zone_ns" ]; then
        echo "WARNING: $dns_name is delegated to other name servers than the zone's. The internet sees:"
        echo "$seen_ns"
        echo "the zone is served by:"
        echo "$zone_ns"
      else
        echo "$dns_name is delegated to the zone's name servers."
      fi
    fi
  fi

  # ---- the secret's guards. Its value is read only for the certificate's
  # issuer and is never printed.
  local exists=false renew=false labels owner issuer
  if labels=$(gcloud secrets describe "$secret" --project "$SECRETS_PROJECT" --format 'json(labels)' 2>"$work/describe.err"); then
    exists=true
    owner=$(printf '%s' "$labels" | python3 -c 'import json, sys; print((json.load(sys.stdin) or {}).get("labels", {}).get("managed-by", ""))')
    if [ "$owner" != terraform ]; then
      echo "ERROR: $secret in $SECRETS_PROJECT was not written by this pipeline (label managed-by='$owner'): a certificate saved by hand is never overwritten. Remove it, or keep managing it by hand."
      return 1
    fi
    issuer=$(gcloud secrets versions access latest --secret "$secret" --project "$SECRETS_PROJECT" 2>/dev/null |
             python3 -c 'import json, sys; print(json.load(sys.stdin).get("tls.crt", ""))' 2>/dev/null |
             openssl x509 -noout -issuer 2>/dev/null || true)
    if [ -z "$issuer" ]; then
      echo "$secret holds no certificate yet."
    elif printf '%s' "$issuer" | grep -q -i staging; then
      echo "$secret holds a staging certificate ($issuer)."
      if [ "$staging" != true ]; then
        # Terraform renews only inside min_days_remaining, so a staging
        # certificate would otherwise stay for about two months.
        echo "staging is off: it is replaced by a production certificate in this run."
        renew=true
      fi
    else
      echo "$secret holds a production certificate ($issuer)."
      if [ "$staging" = true ]; then
        echo "ERROR: $secret holds a production certificate and staging is on: a trusted certificate is never replaced by an untrusted one. Run with staging off (to renew), or test staging in another environment."
        return 1
      fi
    fi
  elif grep -q -i 'NOT_FOUND\|not found' "$work/describe.err"; then
    echo "$secret does not exist yet: this run creates it."
  else
    echo "ERROR: could not read $secret in $SECRETS_PROJECT: $(cat "$work/describe.err")"
    return 1
  fi

  # ---- the module, with this environment's variables.
  module="$work/lets-encrypt"
  cp -r "$root/terraform/lets-encrypt" "$module"
  python3 -c 'import json, sys
doc = json.load(open(sys.argv[1]))["tfvars"]
if sys.argv[3] == "true":
    # Longer than any certificate lasts: reissue whatever is left.
    doc["min_days_remaining"] = 365
json.dump(doc, open(sys.argv[2], "w"), indent=2)' "$request" "$module/lets-encrypt.auto.tfvars.json" "$renew" ||
    { echo "ERROR: the request for $env holds no variables"; return 1; }

  # ---- terraform init. Never older than the Terraform that last wrote this
  # state.
  local need managed
  need=$(bash "$here/terraform_version_guard.sh" gcs "$STATE_BUCKET" "$key") || return 1
  if [ -n "$need" ]; then
    bash "$here/install_terraform.sh" "$need" >/dev/null || return 1
    export PATH="$RUNNER_TEMP/terraform-${need}:$PATH"
  fi
  terraform -chdir="$module" init -input=false -reconfigure -no-color \
    -backend-config="bucket=$STATE_BUCKET" -backend-config="prefix=$key" >"$work/init.log" 2>&1 ||
    { cat "$work/init.log"; echo "ERROR: terraform init failed"; return 1; }
  # Empty-state guard, as on AWS and Azure. An empty state while the secret is
  # there and is the pipeline's means the state was lost, not never created:
  # applying would try to make the secret again.
  managed=$(terraform -chdir="$module" state list 2>/dev/null | grep -c -v '^data\.' || true)
  if [ "${managed:-0}" -eq 0 ] && [ "$exists" = true ]; then
    echo "ERROR: the state gs://$STATE_BUCKET/$key is empty, but $secret is in $SECRETS_PROJECT and is the pipeline's: the state has been lost. The bucket is versioned: restore the state object's earlier version (gcloud storage ls -a gs://$STATE_BUCKET/$key/), or delete the secret if this really is a fresh start."
    return 1
  fi

  # ---- reconcile the state with the ACME endpoint in use, as the AWS
  # buildspec does. Staging and production are separate servers and the
  # account is registered on one of them: after staging changes,
  # acme_certificate's refresh would ask the new server about an account it
  # has never seen (accountDoesNotExist) and the plan would die there. So the
  # certificate and the registration are dropped from the state (state rm, not
  # destroy: nothing is revoked, the superseded certificate is left to expire)
  # and made again on the new server. The account key is kept. The secret is
  # not touched: it gets a new version.
  local moved
  moved=$(MODULE="$module" STAGING="$staging" DRY_RUN="$DRY_RUN" python3 - <<'PY'
import json, os, subprocess, sys

module = os.environ["MODULE"]


def tf(*args):
    return subprocess.run(["terraform", f"-chdir={module}", *args],
                          capture_output=True, text=True, check=True).stdout


def say(text):
    print(text, file=sys.stderr)


want_staging = os.environ["STAGING"] == "true"
wanted = "staging" if want_staging else "production"

raw = tf("state", "pull").strip()
state = json.loads(raw) if raw else {}

# The registration's id is the account URL, so the endpoint recorded in the
# state can be read straight off it.
recorded_url = None
for r in state.get("resources", []):
    if r.get("type") == "acme_registration":
        for i in r.get("instances", []):
            a = i.get("attributes") or {}
            recorded_url = a.get("registration_url") or a.get("id")

if not recorded_url:
    say(f"OK: no ACME registration in state -- first run on {wanted}.")
    print("false")
    sys.exit(0)

have_staging = "acme-staging" in recorded_url
if have_staging == want_staging:
    say(f"OK: state is already on the {wanted} endpoint.")
    print("false")
    sys.exit(0)

have = "staging" if have_staging else "production"
say(f"ACME endpoint changed: {have} -> {wanted}.")
stale = [a for a in tf("state", "list").splitlines()
         if a.startswith(("acme_certificate.", "acme_registration."))]
if os.environ["DRY_RUN"] == "true":
    say("dry run: nothing is removed from the state, so nothing can be planned either. A real run would")
    say(f"issue a new certificate on {wanted} for: {', '.join(stale) or '(nothing)'}")
    print("true")
    sys.exit(0)
for addr in stale:
    say(f"  removing {addr} from state (not destroying it)")
    tf("state", "rm", addr)
say(f"OK: state reconciled -- these will be recreated against {wanted}.")
say("NOTE: the superseded certificate is left to expire, not revoked.")
print("true")
PY
  ) || { echo "ERROR: could not reconcile the state with the ACME endpoint"; return 1; }

  if [ "$DRY_RUN" = true ] && [ "$moved" = true ]; then
    result "$env" planned "dry run: the ACME endpoint changes, so nothing could be planned"
    return 0
  fi

  # ---- plan and apply. -detailed-exitcode: 0 no changes, 2 changes, 1 error.
  # A dry run stops at the plan. Values are sensitive in the plan; only names
  # and the expiry are printed.
  local rc=0
  terraform -chdir="$module" plan -input=false -no-color -out=tfplan -detailed-exitcode || rc=$?
  case "$rc" in
    0) echo "PLAN: no changes (the certificate is not inside its renewal window)" ;;
    2) echo "PLAN: changes, listed above" ;;
    *) echo "ERROR: terraform plan failed"; return 1 ;;
  esac
  if [ "$DRY_RUN" = true ]; then
    echo "dry run: nothing applied."
    result "$env" planned "dry run: planned, nothing applied"
    return 0
  fi
  if [ "$rc" = 2 ]; then
    terraform -chdir="$module" apply -input=false -no-color tfplan || { echo "ERROR: terraform apply failed"; return 1; }
  fi
  # Printed every run, including those that renew nothing: the cheapest check
  # that renewal is still working.
  terraform -chdir="$module" output -json certificate_expiry | tee "$work/expiry.json"
  echo
  result "$env" ok "the certificate is in order" "$work/expiry.json"
  return 0
}

# Which environments: the one asked for, or every one with a request.
if [ -n "$ENVIRONMENT" ]; then
  environments="$ENVIRONMENT"
else
  environments=$(gcloud storage ls "gs://$STATE_BUCKET/environments/*/lets-encrypt/request.json" 2>/dev/null |
                 sed -n 's#^gs://[^/]*/environments/\([^/]*\)/lets-encrypt/request\.json$#\1#p' | sort -u)
  if [ -z "$environments" ]; then
    echo "No environment has asked for a certificate yet (no environments/<environment>/lets-encrypt/request.json in gs://$STATE_BUCKET): nothing to do."
    exit 0
  fi
  echo "Environments with a request: $(echo $environments)"
fi

failed=""
for e in $environments; do
  # What it prints is kept beside the result, for the workflow to show.
  rc=0
  one "$e" > >(tee "$RUNNER_TEMP/le-$e.log") 2>&1 || rc=$?
  sleep 1   # tee's last write
  if [ "$rc" != 0 ]; then
    failed="$failed $e"
    result "$e" failed "the run failed: see last-run.log beside this file, or the job's log"
  fi
  [[ "$e" =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]] &&
    gcloud storage cp --quiet "$RUNNER_TEMP/le-$e.log" "gs://$STATE_BUCKET/environments/$e/lets-encrypt/last-run.log" >/dev/null 2>&1 ||
    echo "WARNING: could not write the log for $e to the state bucket"
done

echo
if [ -n "$failed" ]; then
  echo "FAILED:$failed"
  exit 1
fi
echo "Done: $(echo $environments)"
