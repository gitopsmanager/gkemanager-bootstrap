#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# setup.sh --destroy: remove what setup.sh made in Google Cloud. Not what was
# made WITH it: clusters, environments and shared services are destroyed
# first, each by its own workflow or script (README, "Teardown"), and this
# refuses while a Terraform state in the bucket still holds one of them -- the
# state is what knows how to remove it, and the bucket goes last.
#
# Run by an operator (Owner on the projects), with the environment setup.sh
# was run with: SHARED_PROJECT, REGION, CLUSTER_PROJECTS, and when they were
# set then, NETWORK_PROJECT, ENVIRONMENT_PROJECTS, STATE_BUCKET, REPOSITORY.
#
#   SHARED_PROJECT=... REGION=... CLUSTER_PROJECTS="..." bash setup.sh --destroy
#
# Removed:
#   - the service accounts gom-runner, gom-shared-services and
#     gom-lets-encrypt, and first every role they hold in the projects above
#     (a deleted account's grants stay behind otherwise)
#   - with NETWORK_PROJECT: the two grants GKE's service agents got there
#   - the custom roles: gomCnrmNodePools and gomCnrmAppAccounts (each cluster
#     project), gomEnvironmentCertsDns (each environment project),
#     gomGkeFirewall (the network project). Google Cloud keeps a deleted role
#     for 7 days; a later setup.sh restores it
#   - the Artifact Registry repository, when setup.sh made it (its description
#     says so), with the images in it
#   - the settings (Parameter Manager)
#   - last, the state bucket with every version of everything in it
#
# Kept unless --delete-secrets is given: the secrets (the GitHub Apps' keys,
# the zone certificates, Argo CD's passwords). A later setup finds them there.
#
# Never touched: the APIs that were enabled, the Shared VPC host and its
# attached projects, anything a cluster's operator made for a workload
# (gom-* service accounts in the cluster projects), and the GitHub Apps, which
# are yours to delete in GitHub.
#
# It lists what it will remove and asks for the shared services project's id
# before it changes anything (or --confirm <project id>). Safe to run again
# after a failure: what is gone is skipped.
set -euo pipefail

confirm=""
delete_secrets=0
while [ $# -gt 0 ]; do
  case "$1" in
    --confirm) [ $# -ge 2 ] || { echo "error: --confirm takes the shared services project's id" >&2; exit 1; }
               confirm="$2"; shift ;;
    --confirm=*) confirm="${1#--confirm=}" ;;
    --delete-secrets) delete_secrets=1 ;;
    *) echo "error: unknown argument $1 (--confirm <project id>, --delete-secrets)" >&2; exit 1 ;;
  esac
  shift
done

: "${SHARED_PROJECT:?set SHARED_PROJECT}"
: "${REGION:?set REGION}"
: "${CLUSTER_PROJECTS:?set CLUSTER_PROJECTS (space-separated)}"
STATE_BUCKET="${STATE_BUCKET:-${SHARED_PROJECT}-gke-clusters}"
REPOSITORY="${REPOSITORY:-gitopsmanager}"
NET_PROJECT="${NETWORK_PROJECT:-$SHARED_PROJECT}"
ENVIRONMENT_PROJECTS="${ENVIRONMENT_PROJECTS:-$CLUSTER_PROJECTS}"
# What setup.sh writes on the repository it makes: only that one is removed.
REPOSITORY_DESCRIPTION="GitOps Manager images (copied from GHCR)"
ACCOUNTS="gom-runner gom-shared-services gom-lets-encrypt"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=find-python.sh
source "$here/find-python.sh"
find_python || { echo "error: $PYTHON_PROBLEM" >&2; exit 1; }
command -v gcloud >/dev/null 2>&1 || { echo "error: gcloud (the Google Cloud command line) is not on the PATH" >&2; exit 1; }

say() { printf '\n== %s\n' "$*"; }

# Every project named, once each.
projects=""
for p in $SHARED_PROJECT $CLUSTER_PROJECTS $ENVIRONMENT_PROJECTS $NET_PROJECT; do
  case " $projects " in *" $p "*) ;; *) projects="$projects $p" ;; esac
done

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# ------------------------------------------------- what was made with setup
say "What was made with this setup"
has_bucket=0
if gcloud storage buckets describe "gs://$STATE_BUCKET" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
  has_bucket=1
  # No state at all is an error to gcloud ("matched no objects"): not to this.
  gcloud storage ls "gs://$STATE_BUCKET/**/*.tfstate" > "$work/states" 2>/dev/null || true
  : > "$work/counts"
  while IFS= read -r url; do
    url="${url%$'\r'}"
    [ -n "$url" ] || continue
    # A state that cannot be read counts as in use (-1), never as empty.
    count=$( { gcloud storage cat "$url" 2>/dev/null || true; } | python3 "$here/setup_destroy.py" count)
    printf '%s\t%s\n' "${url#gs://$STATE_BUCKET/}" "$count" >> "$work/counts"
  done < "$work/states"
  rc=0
  python3 "$here/setup_destroy.py" in-use < "$work/counts" || rc=$?
  if [ "$rc" = 3 ]; then
    echo
    echo "error: these Terraform states still hold something. Destroy it first: the state is what" >&2
    echo "knows how to remove it, and it goes with the bucket. Nothing was changed." >&2
    exit 1
  fi
  [ "$rc" = 0 ] || exit "$rc"
  echo "no cluster, environment or shared services left in any state"
else
  echo "the bucket gs://$STATE_BUCKET is not there: no state to look at"
fi

# ----------------------------------------------------------- what is there
exists_account() { gcloud iam service-accounts describe "$1@$SHARED_PROJECT.iam.gserviceaccount.com" --project "$SHARED_PROJECT" >/dev/null 2>&1; }
# role_state <project> <role>: "live", "deleted" or "" (not there).
role_state() {
  local deleted
  deleted=$(gcloud iam roles describe "$2" --project "$1" --format='value(deleted)' 2>/dev/null) || { echo ""; return 0; }
  case "$deleted" in [Tt]rue) echo deleted ;; *) echo live ;; esac
}

roles=""        # "<project>/<role>" of the custom roles setup.sh makes
for p in $CLUSTER_PROJECTS; do roles="$roles $p/gomCnrmNodePools $p/gomCnrmAppAccounts"; done
for p in $ENVIRONMENT_PROJECTS; do roles="$roles $p/gomEnvironmentCertsDns"; done
[ -z "${NETWORK_PROJECT:-}" ] || roles="$roles $NETWORK_PROJECT/gomGkeFirewall"

repository_is_ours=0
if description=$(gcloud artifacts repositories describe "$REPOSITORY" --location "$REGION" --project "$SHARED_PROJECT" --format='value(description)' 2>/dev/null); then
  [ "${description%$'\r'}" != "$REPOSITORY_DESCRIPTION" ] || repository_is_ours=1
  repository_there=1
else
  repository_there=0
fi

gcloud secrets list --project "$SHARED_PROJECT" --format='value(name.basename())' 2>/dev/null \
  | tr -d '\r' | grep -E '^(gkemanager-|gkemanagerzones-|gom-runner-github-app$|gom-record-github-app$)' > "$work/secrets" || true

say "To be removed"
for a in $ACCOUNTS; do
  if exists_account "$a"; then echo "  the service account $a, and every role it holds in:$projects"; fi
done
for pr in $roles; do
  [ "$(role_state "${pr%%/*}" "${pr##*/}")" != live ] || echo "  the role ${pr##*/} in ${pr%%/*}"
done
if [ "$repository_there" = 1 ]; then
  if [ "$repository_is_ours" = 1 ]; then
    echo "  the Artifact Registry repository $REPOSITORY ($REGION), with every image in it"
  else
    echo "  LEFT: the Artifact Registry repository $REPOSITORY, which setup.sh did not make"
  fi
fi
echo "  the settings (Parameter Manager, $SHARED_PROJECT)"
[ "$has_bucket" = 0 ] || echo "  the state bucket gs://$STATE_BUCKET, with every version of every state, log and record in it"
if [ -s "$work/secrets" ]; then
  if [ "$delete_secrets" = 1 ]; then echo "  the secrets:"; else echo "  KEPT (pass --delete-secrets to remove them too): the secrets"; fi
  sed 's/^/    /' "$work/secrets"
fi

if [ -z "$confirm" ]; then
  [ -t 0 ] || { echo "error: to go on, pass --confirm $SHARED_PROJECT (the shared services project's id)" >&2; exit 1; }
  printf '\nType the shared services project'"'"'s id (%s) to remove all of this: ' "$SHARED_PROJECT"
  read -r confirm
fi
[ "$confirm" = "$SHARED_PROJECT" ] || { echo "error: not confirmed: '$confirm' is not $SHARED_PROJECT. Nothing was changed." >&2; exit 1; }

# ------------------------------------------------------------------ removal
# remove_grants <project> <member>: every role the member holds in the
# project, conditioned or not.
remove_grants() {
  local role
  gcloud projects get-iam-policy "$1" --flatten='bindings[].members' \
      --filter="bindings.members=$2" --format='value(bindings.role)' 2>/dev/null | tr -d '\r' | sort -u > "$work/grants" || true
  while IFS= read -r role; do
    [ -n "$role" ] || continue
    gcloud projects remove-iam-policy-binding "$1" --member "$2" --role "$role" --all >/dev/null
    echo "${2#serviceAccount:}: $role in $1 removed"
  done < "$work/grants"
}

say "The service accounts"
for a in $ACCOUNTS; do
  sa="$a@$SHARED_PROJECT.iam.gserviceaccount.com"
  if ! exists_account "$a"; then echo "$sa: not there"; continue; fi
  for p in $projects; do remove_grants "$p" "serviceAccount:$sa"; done
  gcloud iam service-accounts delete "$sa" --project "$SHARED_PROJECT" --quiet >/dev/null
  echo "$sa: deleted"
done

if [ -n "${NETWORK_PROJECT:-}" ]; then
  say "GKE's service agents in $NETWORK_PROJECT"
  for p in $CLUSTER_PROJECTS; do
    [ "$p" = "$NETWORK_PROJECT" ] && continue
    n=$(gcloud projects describe "$p" --format 'value(projectNumber)' | tr -d '\r')
    gke="serviceAccount:service-$n@container-engine-robot.iam.gserviceaccount.com"
    for r in roles/container.hostServiceAgentUser "projects/$NETWORK_PROJECT/roles/gomGkeFirewall"; do
      if gcloud projects remove-iam-policy-binding "$NETWORK_PROJECT" --member "$gke" --role "$r" --all >/dev/null 2>&1; then
        echo "${gke#serviceAccount:}: $r removed"
      else
        echo "${gke#serviceAccount:}: $r not there"
      fi
    done
  done
fi

say "The custom roles"
for pr in $roles; do
  p="${pr%%/*}"; r="${pr##*/}"
  case "$(role_state "$p" "$r")" in
    live) gcloud iam roles delete "$r" --project "$p" --quiet >/dev/null
          echo "role $r in $p: deleted (Google Cloud keeps it 7 days; setup.sh restores it)" ;;
    deleted) echo "role $r in $p: deleted already" ;;
    *) echo "role $r in $p: not there" ;;
  esac
done

say "The Artifact Registry repository"
if [ "$repository_is_ours" = 1 ]; then
  gcloud artifacts repositories delete "$REPOSITORY" --location "$REGION" --project "$SHARED_PROJECT" --quiet >/dev/null
  echo "$REPOSITORY: deleted"
elif [ "$repository_there" = 1 ]; then
  echo "$REPOSITORY: LEFT, setup.sh did not make it"
else
  echo "$REPOSITORY: not there"
fi

if [ "$delete_secrets" = 1 ] && [ -s "$work/secrets" ]; then
  say "The secrets"
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    gcloud secrets delete "$name" --project "$SHARED_PROJECT" --quiet >/dev/null
    echo "secret $name: deleted"
  done < "$work/secrets"
fi

say "The settings"
python3 "$here/setup_destroy.py" delete-settings --project "$SHARED_PROJECT"

say "The state bucket"
if [ "$has_bucket" = 1 ]; then
  gcloud storage rm --recursive --all-versions "gs://$STATE_BUCKET" >/dev/null
  echo "gs://$STATE_BUCKET: deleted, with every version in it"
else
  echo "gs://$STATE_BUCKET: not there"
fi

cat <<EOT

Done. Left for you, because nothing here removes them:
  - the GitHub Apps: your organization's Settings -> Developer settings -> GitHub Apps
  - the runner's entry, if GitHub still lists it: Settings -> Actions -> Runners
  - the APIs that were enabled, and the Shared VPC host and its attached projects
  - Cloud Build's own bucket and logs in $SHARED_PROJECT
EOT
if [ "$delete_secrets" = 0 ] && [ -s "$work/secrets" ]; then
  echo "  - the secrets listed above (the GitHub Apps' keys among them): kept. A later setup.sh finds them there"
fi
