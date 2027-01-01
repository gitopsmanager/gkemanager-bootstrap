#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# Set up the Google Cloud shared services project for GKE clusters: what the
# create (bootstrap-create-cluster.yml) and the runners need before the first
# run. Run once by an operator (Owner on the projects), from a checkout of
# this repo; safe to re-run: it creates what is missing and changes nothing
# that is there.
#
#   1. the APIs, in the shared services project and each cluster project
#   2. the state bucket (versioned, uniform access)
#   3. an Artifact Registry repository, and the runner image copied into it
#      (crane; the image Cloud Run runs, from your registry, not GHCR)
#   4. Config Connector's two custom roles, in each cluster project: the
#      create grants them and makes none, so its identity needs no right to
#      make roles
#   5. the settings, in Parameter Manager (the parameter gom-bootstrap-settings
#      in the shared services project; scripts/settings.py lists them): the
#      workflows read them there, on the runner. Nothing is a GitHub variable
#      or secret
#
# --destroy removes what this script made (scripts/setup-destroy.sh, which
# lists it): the service accounts and their grants, the custom roles, the
# registry, the settings and, last, the state bucket. It refuses while a
# Terraform state still holds a cluster, an environment or shared services,
# asks for the shared services project's id first, and keeps the secrets
# unless --delete-secrets is given. Same environment as below:
#   SHARED_PROJECT=... REGION=... CLUSTER_PROJECTS="..." bash setup.sh --destroy
#
# Then a runner. Either the one this repo makes (the try-out, README "Try it
# from nothing": NETWORK_PROJECT, ENVIRONMENTS=1, RUNNER=1 and
# SHARED_SERVICES=1 below), or GitOps Manager's own (the product's:
# core-stack's terraform/runners-gcp with the role_bindings printed at the end).
#
# Environment:
#   SHARED_PROJECT    the shared services project (secrets, runners, state)
#   REGION            its region, e.g. europe-west1
#   CLUSTER_PROJECTS  space-separated projects GKE clusters go in
#   RUNNER_IMAGE      optional: ghcr.io/gitopsmanager/runner@sha256:... (from
#                     runner-images' newest images.json); skipped when empty
#   RUNNER_CAPTURE_IMAGE optional: ghcr.io/gitopsmanager/runner-capture@sha256:...
#                     (runner-images images/runner-capture, the same images.json):
#                     the images runners' image (State of World captures, with
#                     Playwright and Chromium); skipped when empty, and those
#                     runners then use RUNNER_IMAGE, which has no browser
#   STATE_BUCKET      optional: default <SHARED_PROJECT>-gke-clusters
#   REPOSITORY        optional: the Artifact Registry repository, default gitopsmanager
#   settings, each optional, kept as they are stored when empty or unset:
#   CD_REPO              owner/name of the CD repo
#   CORE_STACK_REF       the core-stack tag or commit (Argo CD's chart, the
#                        runner's two scripts)
#   CORE_STACK_REPO      owner/name of the core-stack repo (default
#                        gitopsmanager/core-stack, public)
#   LETS_ENCRYPT_EMAIL   Let's Encrypt's registration contact: a real,
#                        monitored address
#   DNS_PROJECT          the Cloud DNS zones' project, when a cluster file
#                        names none (default: the shared services project)
#   COST_LABEL_NAME, COST_LABEL_VALUE   a cost label on everything made
#   NETWORK_PROJECT   optional: the project of the one network that shared
#                     services make (or of the existing one their file names).
#                     Set, and apart from the shared services project or a
#                     cluster project: it becomes a Shared VPC host and those
#                     projects are attached to it (needs a Google Cloud
#                     Organization, and Shared VPC Admin on it), and GKE's
#                     service agent of each cluster project gets its host role
#                     there and a custom role for the firewall rules its
#                     clusters need. Nobody gets the use of the whole network:
#                     each subnet is shared out when it is made, to who uses it
#                     (the cluster's create; shared services). The same as
#                     every other project: nothing is shared out. Unset:
#                     nothing of this is done
#   ENVIRONMENTS      optional: 1 to also make the two identities the
#                     from-nothing path runs as, inside Google Cloud (README,
#                     "Try it from nothing"):
#                       gom-shared-services  the Cloud Build build that makes
#                                            shared services (a network, a NAT,
#                                            a resolver, the runner, the
#                                            certificate job)
#                       gom-lets-encrypt     the certificate job (Cloud Run)
#                     Nothing on GitHub may act as either: no workload
#                     identity pool is made. Skipped when empty or unset:
#                     nothing below changes, and nothing more is made
#   RUNNER            optional: 1 to also make the identity of the runner that
#                     shared services make: the service account gom-runner in
#                     the shared services project, with what the create, the
#                     environment's DNS, core-stack's install and the example
#                     app need (listed where it is made, below). One broad
#                     identity, for a try-out: every workflow that runs on the
#                     runner acts as it. Skipped when empty or unset
#   SHARED_SERVICES   optional: 1 to make shared services at the end
#                     (scripts/shared-services.sh apply: a Cloud Build build,
#                     as gom-shared-services), from
#                     shared-services/shared-services.json. Needs ENVIRONMENTS=1
#                     now or before, RUNNER=1 with runner.create, and the
#                     GitHub Apps stored (scripts/create-apps.sh)
#   with ENVIRONMENTS=1 or RUNNER=1:
#   ENVIRONMENT_PROJECTS optional: space-separated projects environments go in
#                        (their zones), default CLUSTER_PROJECTS
set -euo pipefail

# --destroy, anywhere on the line: the teardown, with the other arguments.
for arg in "$@"; do
  if [ "$arg" = --destroy ]; then
    rest=()
    for a in "$@"; do [ "$a" = --destroy ] || rest+=("$a"); done
    exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/setup-destroy.sh" ${rest[@]+"${rest[@]}"}
  fi
done

: "${SHARED_PROJECT:?set SHARED_PROJECT}"
: "${REGION:?set REGION}"
: "${CLUSTER_PROJECTS:?set CLUSTER_PROJECTS (space-separated)}"
STATE_BUCKET="${STATE_BUCKET:-${SHARED_PROJECT}-gke-clusters}"
REPOSITORY="${REPOSITORY:-gitopsmanager}"

# The one network's project: only when asked for (NETWORK_PROJECT), or for the
# identities and the runner, where it defaults to the shared services project.
NET_PROJECT="${NETWORK_PROJECT:-$SHARED_PROJECT}"
ENVIRONMENT_PROJECTS="${ENVIRONMENT_PROJECTS:-$CLUSTER_PROJECTS}"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Python, for the settings (scripts/settings.py).
# shellcheck source=scripts/find-python.sh
source "$here/scripts/find-python.sh"
find_python || { echo "error: $PYTHON_PROBLEM" >&2; exit 1; }

say() { printf '\n== %s\n' "$*"; }

# ensure_role <project> <role id> <title> <description> <permissions,comma-separated>
# A custom role of the project: made when missing; when there, given any
# permission of this release that it lacks, and otherwise left as it is.
#
# A deleted custom role is still there for a while: Google Cloud keeps it for
# 7 days, describe still answers for it (with deleted: true), and a grant of
# it is refused ("Cannot add new grants to deleted role"). So a project that
# was used before, and cleaned up, has the role but cannot use it. Such a role
# is restored, and given this release's permissions, since nothing says what
# it held when it was deleted.
ensure_role() {
  local deleted
  if deleted=$(gcloud iam roles describe "$2" --project "$1" --format='value(deleted)' 2>/dev/null); then
    if [[ "$deleted" == [Tt]rue ]]; then
      gcloud iam roles undelete "$2" --project "$1" >/dev/null
      gcloud iam roles update "$2" --project "$1" --title "$3" --description "$4" --stage GA --permissions "$5" --quiet >/dev/null
      echo "role $2 was deleted in $1: restored, with this release's permissions"
    else
      # A role made by an earlier release may lack a permission this release
      # added. Only what is missing is added: nothing is taken away, so what
      # you added to the role yourself stays.
      local have want missing=""
      have=$(gcloud iam roles describe "$2" --project "$1" --format='value(includedPermissions)' 2>/dev/null | tr ';' '\n')
      for want in ${5//,/ }; do
        grep -qxF "$want" <<<"$have" || missing="${missing:+$missing,}$want"
      done
      if [[ -n "$missing" ]]; then
        gcloud iam roles update "$2" --project "$1" --add-permissions "$missing" --quiet >/dev/null
        echo "role $2 exists in $1: added $missing"
      else
        echo "role $2 exists in $1"
      fi
    fi
  else
    # After those 7 days the role is gone for good, but Google Cloud keeps its
    # id back for 30 more: making it again is then refused.
    gcloud iam roles create "$2" --project "$1" --title "$3" --description "$4" --stage GA --permissions "$5" >/dev/null \
      || { echo "ERROR: the role $2 could not be made in $1. If it was deleted there more than a week ago, Google Cloud keeps its id back for 30 more days: use another project until then." >&2; return 1; }
    echo "role $2 made in $1"
  fi
}

# retry_iam <gcloud iam command...>: a service account made moments ago is not
# always known to IAM yet, and a binding that names it is then refused with
# "Service account ... does not exist". Try again for up to about a minute;
# any other error is returned at once. Output is dropped, as at the call sites.
retry_iam() {
  local err attempt
  err=$(mktemp)
  for attempt in 1 2 3 4 5 6 7; do
    if "$@" >/dev/null 2>"$err"; then
      rm -f "$err"
      return 0
    fi
    if ! grep -q 'Service account .* does not exist' "$err" || [ "$attempt" = 7 ]; then
      cat "$err" >&2
      rm -f "$err"
      return 1
    fi
    echo "IAM does not know a service account just made yet; trying again in 10s ($attempt/6)" >&2
    sleep 10
  done
}

# grant <project> <member> <role>
grant() {
  retry_iam gcloud projects add-iam-policy-binding "$1" --member "$2" --role "$3" --condition None
  echo "${2#serviceAccount:}: $3 in $1"
}

say "APIs"
shared_apis=(secretmanager.googleapis.com run.googleapis.com cloudfunctions.googleapis.com
  cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com iam.googleapis.com
  iamcredentials.googleapis.com cloudresourcemanager.googleapis.com dns.googleapis.com compute.googleapis.com
  parametermanager.googleapis.com cloudscheduler.googleapis.com logging.googleapis.com)
gcloud services enable "${shared_apis[@]}" --project "$SHARED_PROJECT"
for p in $CLUSTER_PROJECTS; do
  gcloud services enable container.googleapis.com compute.googleapis.com iam.googleapis.com \
    cloudresourcemanager.googleapis.com --project "$p"
done

say "State bucket gs://$STATE_BUCKET"
if gcloud storage buckets describe "gs://$STATE_BUCKET" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
  echo "exists"
else
  gcloud storage buckets create "gs://$STATE_BUCKET" --project "$SHARED_PROJECT" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention
  # Versioned: a state file can be got back.
  gcloud storage buckets update "gs://$STATE_BUCKET" --versioning
fi

say "Artifact Registry $REGION-docker.pkg.dev/$SHARED_PROJECT/$REPOSITORY"
if gcloud artifacts repositories describe "$REPOSITORY" --location "$REGION" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
  echo "exists"
else
  gcloud artifacts repositories create "$REPOSITORY" --repository-format docker --location "$REGION" \
    --project "$SHARED_PROJECT" --description "GitOps Manager images (copied from GHCR)"
fi

if [ -n "${RUNNER_IMAGE:-}" ]; then
  say "Runner image"
  command -v crane >/dev/null || { echo "crane is needed to copy the image (go-containerregistry)"; exit 1; }
  digest="${RUNNER_IMAGE##*@}"
  [[ "$digest" == sha256:* ]] || { echo "RUNNER_IMAGE must be pinned by digest (...@sha256:...)"; exit 1; }
  target="$REGION-docker.pkg.dev/$SHARED_PROJECT/$REPOSITORY/runner"
  gcloud auth print-access-token | crane auth login "$REGION-docker.pkg.dev" -u oauth2accesstoken --password-stdin
  crane copy "$RUNNER_IMAGE" "$target:${digest#sha256:}"
  echo "runner_image = \"$target@$digest\""
  runner_image_copied="$target@$digest"
fi

if [ -n "${RUNNER_CAPTURE_IMAGE:-}" ]; then
  say "Images runners' image (runner-capture)"
  command -v crane >/dev/null || { echo "crane is needed to copy the image (go-containerregistry)"; exit 1; }
  digest="${RUNNER_CAPTURE_IMAGE##*@}"
  [[ "$digest" == sha256:* ]] || { echo "RUNNER_CAPTURE_IMAGE must be pinned by digest (...@sha256:...)"; exit 1; }
  target="$REGION-docker.pkg.dev/$SHARED_PROJECT/$REPOSITORY/runner-capture"
  gcloud auth print-access-token | crane auth login "$REGION-docker.pkg.dev" -u oauth2accesstoken --password-stdin
  crane copy "$RUNNER_CAPTURE_IMAGE" "$target:${digest#sha256:}"
  echo "images_image = \"$target@$digest\""
fi

# Config Connector's identity on a cluster (terraform/cluster-identities/cnrm)
# is granted two custom roles of the cluster's project: node pool create,
# update and delete, and service accounts (the grant narrows it to gom-*
# ones). Made here, once per project, by the operator: the create only
# grants them.
# GKE has no container.nodePools.* IAM permissions: node pool create, update
# and delete are authorized by container.clusters.update, and get and list
# by container.clusters.get (GKE "API permissions"). container.clusters.update
# also allows updating the cluster itself; it is the narrowest permission
# GKE offers for node pool changes.
# compute.instanceGroupManagers.get: after it creates a pool, Config Connector
# reads the pool's instance group managers; without it that read is refused
# (403) and the pool never becomes Ready.
say "Config Connector's custom roles"
for p in $CLUSTER_PROJECTS; do
  ensure_role "$p" gomCnrmNodePools "GitOps Manager node pools" \
    "Config Connector on a GKE cluster: node pool calls only (gkemanager-bootstrap)" \
    container.clusters.get,container.clusters.update,container.operations.get,container.operations.list,compute.instanceGroupManagers.get
  ensure_role "$p" gomCnrmAppAccounts "GitOps Manager workload identities" \
    "Config Connector on a GKE cluster: service accounts and their IAM policies (gkemanager-bootstrap)" \
    iam.serviceAccounts.create,iam.serviceAccounts.delete,iam.serviceAccounts.get,iam.serviceAccounts.list,iam.serviceAccounts.update,iam.serviceAccounts.getIamPolicy,iam.serviceAccounts.setIamPolicy
done

# Opt-in (NETWORK_PROJECT): the one network's project. Apart from a project
# that uses the network, it is a Shared VPC host and they are its service
# projects: their clusters and the runner then sit on its subnets.
if [ -n "${NETWORK_PROJECT:-}" ]; then
  say "Network project $NETWORK_PROJECT"
  gcloud services enable compute.googleapis.com dns.googleapis.com --project "$NETWORK_PROJECT"
  service_projects=""
  for p in $SHARED_PROJECT $CLUSTER_PROJECTS; do
    [ "$p" = "$NETWORK_PROJECT" ] && continue
    case " $service_projects " in *" $p "*) ;; *) service_projects="$service_projects $p" ;; esac
  done
  if [ -z "$service_projects" ]; then
    echo "every project is $NETWORK_PROJECT: nothing to share out"
  else
    if [ "$(gcloud compute projects describe "$NETWORK_PROJECT" --format 'value(xpnProjectStatus)')" = HOST ]; then
      echo "$NETWORK_PROJECT: a Shared VPC host already"
    else
      gcloud compute shared-vpc enable "$NETWORK_PROJECT"
    fi
    for p in $service_projects; do
      if [ "$(gcloud compute shared-vpc get-host-project "$p" --format 'value(name)' 2>/dev/null)" = "$NETWORK_PROJECT" ]; then
        echo "$p: attached already"
      else
        gcloud compute shared-vpc associated-projects add "$p" --host-project "$NETWORK_PROJECT"
      fi
    done
    # GKE in a service project. Its service agent gets, in the host project:
    #   - Host Service Agent User, which Google asks for at project level
    #   - the firewall rules its clusters need, and nothing else of the
    #     host's security: a custom role with the permissions Google's Shared
    #     VPC page lists, in place of Compute Security Admin
    # The use of a subnet (Compute Network User) is not given here: each
    # cluster's create gives it on the cluster's own subnet, to this agent and
    # to the Google APIs agent (terraform/create-cluster/0-network).
    ensure_role "$NETWORK_PROJECT" gomGkeFirewall "GitOps Manager: GKE firewall rules" \
      "GKE's service agent of a service project: the firewall rules its clusters need (gkemanager-bootstrap)" \
      compute.networks.updatePolicy,compute.firewalls.list,compute.firewalls.get,compute.firewalls.create,compute.firewalls.update,compute.firewalls.delete
    for p in $CLUSTER_PROJECTS; do
      [ "$p" = "$NETWORK_PROJECT" ] && continue
      n=$(gcloud projects describe "$p" --format 'value(projectNumber)')
      gke="serviceAccount:service-$n@container-engine-robot.iam.gserviceaccount.com"
      grant "$NETWORK_PROJECT" "$gke" roles/container.hostServiceAgentUser
      grant "$NETWORK_PROJECT" "$gke" "projects/$NETWORK_PROJECT/roles/gomGkeFirewall"
    done
    # The runner (Cloud Run, in the shared services project) on a host subnet:
    # shared services give Cloud Run's service agent the use of the shared
    # services subnet when they make it (terraform/shared-services).
    # The agent exists once Cloud Run has been used; ask for it now, so that
    # grant has someone to name.
    if [ "$SHARED_PROJECT" != "$NETWORK_PROJECT" ]; then
      gcloud beta services identity create --service run.googleapis.com --project "$SHARED_PROJECT" --quiet >/dev/null 2>&1 || true
      echo "Cloud Run's service agent of $SHARED_PROJECT: asked for"
    fi
  fi
fi

# bucket_grant <account> <role> <title> <description> <expression>: a role on
# the state bucket, for part of it only.
bucket_condition=$(mktemp)
trap 'rm -f "$bucket_condition"' EXIT
bucket_grant() {
  {
    echo "title: $3"
    echo "description: $4"
    echo "expression: '$5'"
  } > "$bucket_condition"
  retry_iam gcloud storage buckets add-iam-policy-binding "gs://$STATE_BUCKET" --member "serviceAccount:$1" \
    --role "$2" --condition-from-file "$bucket_condition"
  echo "${1%%@*}: $2 on gs://$STATE_BUCKET ($4)"
}

# account <name> <display name>: a service account of the shared services
# project, made when missing.
account() {
  if gcloud iam service-accounts describe "$1@$SHARED_PROJECT.iam.gserviceaccount.com" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
    echo "$1@$SHARED_PROJECT.iam.gserviceaccount.com: exists"
  else
    gcloud iam service-accounts create "$1" --project "$SHARED_PROJECT" --display-name "$2"
  fi
}

shared_services_sa="gom-shared-services@$SHARED_PROJECT.iam.gserviceaccount.com"
lets_encrypt_sa="gom-lets-encrypt@$SHARED_PROJECT.iam.gserviceaccount.com"
runner_sa="gom-runner@$SHARED_PROJECT.iam.gserviceaccount.com"

# Opt-in (ENVIRONMENTS=1): the two identities the from-nothing path runs as,
# both inside Google Cloud, each with only what its own work needs:
#   gom-shared-services   the Cloud Build build scripts/shared-services.sh
#                         starts: networks, routers, NATs and DNS policies in
#                         the network project; Cloud Run (the runner's worker
#                         pool, the certificate job) and Cloud Scheduler (the
#                         job's weekly start) in the shared services project;
#                         the state bucket's folder shared-services/ (its
#                         state, the build's source, its log and its record)
#   gom-lets-encrypt      the certificate job: record sets in the environment
#                         projects' zones (the DNS-01 challenge, a custom
#                         role: it can make or delete no zone); the
#                         gkemanagerzones-<prefix>-dns-zone-certs secrets in the shared
#                         services project and no other secret; in the state
#                         bucket its own source (lets-encrypt/source/, read
#                         only) and each environment's lets-encrypt/ folder
#                         (the state, which holds the certificate's private
#                         key, and the request and result beside it)
# Neither is the create's identity, and neither reads a cluster's state.
# Nothing on GitHub may act as either: a build is started, and the job is
# started, by who has the right to start it (you; the runner, with RUNNER=1).
# (From before 24 Dec 2026 and no longer made or used: the workload identity
# pool gom-github with its provider gom-environments, and the service accounts
# gom-environment-network, gom-environment-dns and gom-environment-certs.
# Delete them by hand if a project has them.)
if [ "${ENVIRONMENTS:-}" = 1 ]; then
  env_certs_role=gomEnvironmentCertsDns

  say "Environments: APIs"
  for p in $ENVIRONMENT_PROJECTS; do
    gcloud services enable compute.googleapis.com dns.googleapis.com --project "$p"
  done
  gcloud services enable compute.googleapis.com dns.googleapis.com --project "$NET_PROJECT"

  say "Environments: service accounts"
  account gom-shared-services "Shared services (Cloud Build, gkemanager-bootstrap)"
  account gom-lets-encrypt "Environment certificates (Cloud Run job, gkemanager-bootstrap)"

  say "Environments: roles"
  # Shared services: the network, its NAT and its DNS policy in the network
  # project; the runner's worker pool, the certificate job and its schedule in
  # the shared services project; its own log.
  grant "$NET_PROJECT" "serviceAccount:$shared_services_sa" roles/compute.networkAdmin
  grant "$NET_PROJECT" "serviceAccount:$shared_services_sa" roles/dns.admin
  # Cloud Run checks that the deployer can read the runner image in Artifact Registry.
  for r in roles/run.admin roles/cloudscheduler.admin roles/logging.logWriter roles/artifactregistry.reader; do
    grant "$SHARED_PROJECT" "serviceAccount:$shared_services_sa" "$r"
  done
  # It makes the certificate job, which runs as gom-lets-encrypt, and the
  # schedule, which starts the job as that account too.
  retry_iam gcloud iam service-accounts add-iam-policy-binding "$lets_encrypt_sa" --project "$SHARED_PROJECT" \
    --role roles/iam.serviceAccountUser --member "serviceAccount:$shared_services_sa"
  echo "gom-shared-services: may make the job that runs as gom-lets-encrypt"
  bucket_grant "$shared_services_sa" roles/storage.objectAdmin shared-services \
    "shared-services/ only" \
    "resource.name.startsWith(\"projects/_/buckets/$STATE_BUCKET/objects/shared-services/\") || api.getAttribute(\"storage.googleapis.com/objectListPrefix\", \"\").startsWith(\"shared-services/\")"

  for p in $ENVIRONMENT_PROJECTS; do
    # The certificates' DNS-01 challenge: record sets and their changes, and
    # reading the zone. Not zones themselves, and nothing else of Cloud DNS.
    ensure_role "$p" "$env_certs_role" "Environment certificates: DNS-01 records" \
      "Write the Let's Encrypt challenge record in a Cloud DNS zone (gkemanager-bootstrap, the certificate job)" \
      dns.managedZones.get,dns.managedZones.list,dns.resourceRecordSets.list,dns.resourceRecordSets.get,dns.resourceRecordSets.create,dns.resourceRecordSets.update,dns.resourceRecordSets.delete,dns.changes.create,dns.changes.get,dns.changes.list
    grant "$p" "serviceAccount:$lets_encrypt_sa" "projects/$p/roles/$env_certs_role"
  done
  # The zone certificates: the secrets named gkemanagerzones-<prefix>-dns-zone-certs in the
  # shared services project, and no other secret.
  {
    echo 'title: zone-certificates'
    echo 'description: Only the zone certificates (gkemanagerzones-<prefix>-dns-zone-certs)'
    echo "expression: 'resource.name.endsWith(\"-dns-zone-certs\") || resource.name.extract(\"/secrets/{secret}/versions/\").endsWith(\"-dns-zone-certs\")'"
  } > "$bucket_condition"
  retry_iam gcloud projects add-iam-policy-binding "$SHARED_PROJECT" --member "serviceAccount:$lets_encrypt_sa" \
    --role roles/secretmanager.admin --condition-from-file "$bucket_condition"
  echo "gom-lets-encrypt: roles/secretmanager.admin in $SHARED_PROJECT (the zone certificates only)"
  # Each environment's lets-encrypt/ folder, and the names under
  # environments/ (it looks for every environment's request).
  bucket_grant "$lets_encrypt_sa" roles/storage.objectAdmin lets-encrypt-state \
    "environments/<environment>/lets-encrypt/ only" \
    "(resource.name.startsWith(\"projects/_/buckets/$STATE_BUCKET/objects/environments/\") && resource.name.extract(\"/objects/environments/{environment}/lets-encrypt/\") != \"\") || api.getAttribute(\"storage.googleapis.com/objectListPrefix\", \"\").startsWith(\"environments/\")"
  bucket_grant "$lets_encrypt_sa" roles/storage.objectViewer lets-encrypt-source \
    "lets-encrypt/source/ only, to read" \
    "resource.name.startsWith(\"projects/_/buckets/$STATE_BUCKET/objects/lets-encrypt/source/\") || api.getAttribute(\"storage.googleapis.com/objectListPrefix\", \"\").startsWith(\"lets-encrypt/source/\")"
fi

# Opt-in (RUNNER=1): the identity of the one runner shared services make. The
# create, the environment's DNS, core-stack's install and the example app's
# deploy all run on it, so it holds what all of them need:
#   each cluster project     create clusters, their node service accounts and
#                            Config Connector's identity (its two custom roles
#                            are made above, so the runner makes no role)
#   each environment project Cloud DNS (the environment's zones)
#   the shared services      secrets (the Argo CD admin password, the GitHub
#   project                  Apps, the zone certificates), IAM (External
#                            Secrets' grant, the nodes' image pull), push to
#                            the Artifact Registry (the example app), reading
#                            the settings, starting the certificate job, and
#                            starting a shared services build
#   the network project      each cluster's own subnet, and who may use it;
#                            attaching a private zone to the network
#   the state bucket         every state in it
# Broad, and one identity: any workflow of the GitHub organization that asks
# for the runner's labels acts as it. A try-out; GitOps Manager's own runners
# (the product) split this up.
if [ "${RUNNER:-}" = 1 ]; then
  say "Runner: service account $runner_sa"
  account gom-runner "GitHub Actions runner (gkemanager-bootstrap)"
  for p in $CLUSTER_PROJECTS; do
    for r in roles/container.admin roles/iam.serviceAccountAdmin roles/iam.serviceAccountUser \
             roles/resourcemanager.projectIamAdmin; do
      grant "$p" "serviceAccount:$runner_sa" "$r"
    done
  done
  for p in $ENVIRONMENT_PROJECTS; do
    gcloud services enable dns.googleapis.com --project "$p"
    grant "$p" "serviceAccount:$runner_sa" roles/dns.admin
  done
  # Settings; the certificate job (start it with the environment's name, and
  # wait for it); a shared services build (start it, and read how it ended).
  # Service Usage Consumer goes with Cloud Build Editor: Google's "Configure
  # access to Cloud Build resources" page asks for it to run gcloud builds.
  for r in roles/secretmanager.admin roles/resourcemanager.projectIamAdmin roles/artifactregistry.writer \
           roles/parametermanager.parameterViewer roles/run.jobsExecutorWithOverrides roles/run.viewer \
           roles/cloudbuild.builds.editor roles/serviceusage.serviceUsageConsumer; do
    grant "$SHARED_PROJECT" "serviceAccount:$runner_sa" "$r"
  done
  # A private zone is attached to the network: that is asked of the network's
  # project (dns.networks.bindPrivateDNSZone).
  for r in roles/compute.networkAdmin roles/compute.networkUser roles/dns.admin; do
    grant "$NET_PROJECT" "serviceAccount:$runner_sa" "$r"
  done
  # The bucket policy already holds the conditioned grants above, and gcloud
  # refuses an unconditioned binding on such a policy unless told --condition=None.
  retry_iam gcloud storage buckets add-iam-policy-binding "gs://$STATE_BUCKET" --member "serviceAccount:$runner_sa" \
    --role roles/storage.objectAdmin --condition=None
  echo "gom-runner: roles/storage.objectAdmin on gs://$STATE_BUCKET"
  if gcloud iam service-accounts describe "$shared_services_sa" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
    # The build deploys the worker pool that runs as the runner.
    retry_iam gcloud iam service-accounts add-iam-policy-binding "$runner_sa" --project "$SHARED_PROJECT" \
      --role roles/iam.serviceAccountUser --member "serviceAccount:$shared_services_sa"
    echo "gom-shared-services: may deploy the worker pool that runs as gom-runner"
    # The shared-services workflow, on the runner, starts a build that runs as
    # gom-shared-services.
    retry_iam gcloud iam service-accounts add-iam-policy-binding "$shared_services_sa" --project "$SHARED_PROJECT" \
      --role roles/iam.serviceAccountUser --member "serviceAccount:$runner_sa"
    echo "gom-runner: may start a build that runs as gom-shared-services"
  else
    echo "gom-shared-services does not exist yet: run this again with ENVIRONMENTS=1 and RUNNER=1 together"
  fi
fi

# The settings: what the workflows read on the runner. Kept as they are
# stored when a value is empty here; a new version only when something
# changes.
say "Settings (Parameter Manager, $SHARED_PROJECT)"
settings=(--set "CREATE_CLUSTER_STATE_BUCKET=$STATE_BUCKET" --set "SECRETS_PROJECT=$SHARED_PROJECT"
  --set "REGION=$REGION" --set "NETWORK_PROJECT=${NETWORK_PROJECT:-}" --set "DNS_PROJECT=${DNS_PROJECT:-}"
  --set "CD_REPO=${CD_REPO:-}" --set "CORE_STACK_REF=${CORE_STACK_REF:-}" --set "CORE_STACK_REPO=${CORE_STACK_REPO:-}"
  --set "LETS_ENCRYPT_EMAIL=${LETS_ENCRYPT_EMAIL:-}"
  --set "COST_LABEL_NAME=${COST_LABEL_NAME:-}" --set "COST_LABEL_VALUE=${COST_LABEL_VALUE:-}"
  --set "RUNNER_IMAGE=${runner_image_copied:-}")
[ "${ENVIRONMENTS:-}" != 1 ] || settings+=(--set "SHARED_SERVICES_SERVICE_ACCOUNT=$shared_services_sa"
  --set "LETS_ENCRYPT_SERVICE_ACCOUNT=$lets_encrypt_sa")
[ "${RUNNER:-}" != 1 ] || settings+=(--set "RUNNER_SERVICE_ACCOUNT=$runner_sa")
python3 "$here/scripts/settings.py" write --project "$SHARED_PROJECT" "${settings[@]}"
python3 "$here/scripts/settings.py" show --project "$SHARED_PROJECT"

# Opt-in (SHARED_SERVICES=1): make shared services now, inside Google Cloud.
if [ "${SHARED_SERVICES:-}" = 1 ]; then
  say "Shared services (Cloud Build)"
  # A grant made a moment ago can take a minute to hold: when the build is
  # refused for a missing permission, run this again.
  bash "$here/scripts/shared-services.sh" apply
fi

say "Next"
cat <<EOF
The settings are stored: nothing to set on GitHub. To change one later:
  bash scripts/settings.sh write --project $SHARED_PROJECT --set CD_REPO=<owner>/<cd repo>
Still to do on GitHub, once: Settings > Actions > General > Workflow
permissions > Allow GitHub Actions to create and approve pull requests (the
create commits its record through one).
EOF
missing=""
for k in CD_REPO CORE_STACK_REF; do
  python3 "$here/scripts/settings.py" read --project "$SHARED_PROJECT" 2>/dev/null | grep -q "^$k=" || missing="$missing $k"
done
[ -z "$missing" ] || echo "Not set yet, and the create needs them:$missing"

if [ "${ENVIRONMENTS:-}" = 1 ] || [ "${RUNNER:-}" = 1 ]; then
  cat <<EOF

From nothing (README, "Try it from nothing"): scripts/create-apps.sh stores
the GitHub Apps; copy shared-services/examples/example.json to
shared-services/shared-services.json and environments/examples/example-dev.json to
environments/<environment>.json; then
  bash scripts/shared-services.sh apply       (or this again with SHARED_SERVICES=1)
and, on the runner that makes: the workflows environment-dns, lets-encrypt and
bootstrap-create-cluster.
EOF
fi

cat <<EOF

With GitOps Manager's own runners instead (not RUNNER=1): core-stack
terraform/runners-gcp, role_bindings for the create (each cluster project, and
the shared services project):
EOF
for p in $CLUSTER_PROJECTS; do
  for r in roles/container.admin roles/iam.serviceAccountAdmin roles/iam.serviceAccountUser roles/resourcemanager.projectIamAdmin; do
    echo "  { project = \"$p\", role = \"$r\" },"
  done
done
for r in roles/secretmanager.admin roles/resourcemanager.projectIamAdmin roles/parametermanager.parameterViewer; do
  echo "  { project = \"$SHARED_PROJECT\", role = \"$r\" },"
done
echo "and roles/storage.objectAdmin on gs://$STATE_BUCKET:"
echo "  gcloud storage buckets add-iam-policy-binding gs://$STATE_BUCKET --member serviceAccount:<runners SA> --role roles/storage.objectAdmin --condition=None"
