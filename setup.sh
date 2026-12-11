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
#   4. prints the repository variables to set in this repo
#
# Then: core-stack's terraform/runners-gcp (the runners, as the module's README
# says), with role_bindings for the create (below), and the bootstrap GitHub
# App's webhook pointed at its scaler.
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
#   ENVIRONMENTS      optional: 1 to also make the sign-ins the environment
#                     workflows use (environment-network.yml, environment-dns.yml,
#                     lets-encrypt.yml: a network, Cloud DNS zones and their
#                     certificate from nothing; README, "Environments"). They
#                     run on GitHub's own runners, so this is Workload Identity
#                     Federation from this repo on GitHub, to a service account
#                     per workflow (gom-environment-network, -dns, -certs) that
#                     only that workflow file may act as. Skipped when empty or
#                     unset: nothing below changes, and nothing more is made
#   with ENVIRONMENTS=1:
#   GITHUB_REPO          owner/name of this repository on GitHub: the only one
#                        that may sign in
#   ENVIRONMENTS_BRANCH  optional: the only branch whose runs may sign in,
#                        default main
#   ENVIRONMENT_PROJECTS optional: space-separated projects environments go in
#                        (their networks and zones), default CLUSTER_PROJECTS
set -euo pipefail

: "${SHARED_PROJECT:?set SHARED_PROJECT}"
: "${REGION:?set REGION}"
: "${CLUSTER_PROJECTS:?set CLUSTER_PROJECTS (space-separated)}"
STATE_BUCKET="${STATE_BUCKET:-${SHARED_PROJECT}-gke-clusters}"
REPOSITORY="${REPOSITORY:-gitopsmanager}"

say() { printf '\n== %s\n' "$*"; }

say "APIs"
shared_apis=(secretmanager.googleapis.com run.googleapis.com cloudfunctions.googleapis.com
  cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com iam.googleapis.com
  iamcredentials.googleapis.com cloudresourcemanager.googleapis.com dns.googleapis.com compute.googleapis.com)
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

# Opt-in (ENVIRONMENTS=1): the environment workflows' sign-ins. One pool and
# provider, and a service account per workflow, each of which only its own
# workflow file on the one branch may act as, with only what that workflow
# needs:
#   gom-environment-network  environment-network.yml  networks, routers and
#                            NATs in the environment projects; the state under
#                            environments/<environment>/network/
#   gom-environment-dns      environment-dns.yml      Cloud DNS in the
#                            environment projects; the state under .../dns/
#   gom-environment-certs    lets-encrypt.yml         record sets in those
#                            projects' zones (the DNS-01 challenge, a custom
#                            role); the <prefix>-dns-zone-certs secrets in the
#                            shared services project; the state under
#                            .../lets-encrypt/ (it holds the private key)
# None is the create's identity, and none reads a cluster's state or another
# unit's. environment-cluster-file.yml does not sign in to Google Cloud.
#
# The workflow is the token's workflow_ref claim
# (<owner>/<repo>/.github/workflows/<file>@refs/heads/<branch>): the workflow
# the run is of. These workflows are started by workflow_dispatch and define
# their jobs themselves, so that is the file whose steps ask for the token.
# job_workflow_ref names the same file for such a job, but is documented for
# jobs that come from a reusable workflow, which these are not. Renaming a
# workflow file, or running it from another branch, ends its sign-in until
# this is run again.
if [ "${ENVIRONMENTS:-}" = 1 ]; then
  : "${GITHUB_REPO:?set GITHUB_REPO (owner/name of this repository on GitHub) with ENVIRONMENTS=1}"
  [[ "$GITHUB_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "GITHUB_REPO must be owner/name"; exit 1; }
  ENVIRONMENTS_BRANCH="${ENVIRONMENTS_BRANCH:-main}"
  ENVIRONMENT_PROJECTS="${ENVIRONMENT_PROJECTS:-$CLUSTER_PROJECTS}"
  env_pool=gom-github
  env_provider=gom-environments
  env_certs_role=gomEnvironmentCertsDns
  shared_number=$(gcloud projects describe "$SHARED_PROJECT" --format 'value(projectNumber)')
  env_condition=$(mktemp)

  # env_sa <unit>: the unit's service account.
  env_sa() { echo "gom-environment-$1@$SHARED_PROJECT.iam.gserviceaccount.com"; }

  # env_account <unit> <workflow file> <display name>: the service account,
  # and its one principal: that workflow file on the branch, in this repo.
  env_account() {
    local unit=$1 workflow=$2 display=$3 sa
    sa=$(env_sa "$unit")
    if gcloud iam service-accounts describe "$sa" --project "$SHARED_PROJECT" >/dev/null 2>&1; then
      echo "$sa: exists"
    else
      gcloud iam service-accounts create "gom-environment-$unit" --project "$SHARED_PROJECT" --display-name "$display"
    fi
    gcloud iam service-accounts add-iam-policy-binding "$sa" --project "$SHARED_PROJECT" \
      --role roles/iam.workloadIdentityUser \
      --member "principalSet://iam.googleapis.com/projects/$shared_number/locations/global/workloadIdentityPools/$env_pool/attribute.workflow_ref/$GITHUB_REPO/.github/workflows/$workflow@refs/heads/$ENVIRONMENTS_BRANCH" >/dev/null
    echo "$sa: only .github/workflows/$workflow at refs/heads/$ENVIRONMENTS_BRANCH may act as it"
  }

  # env_state <unit> <state folder>: the unit's own state, and nothing else in
  # the bucket: objects under environments/<environment>/<state folder>/, and
  # listing that folder (Terraform lists it for its workspaces).
  env_state() {
    local unit=$1 folder=$2
    {
      echo "title: environments-$folder-state"
      echo "description: Only the state under environments/<environment>/$folder/"
      echo "expression: '(resource.name.startsWith(\"projects/_/buckets/$STATE_BUCKET/objects/environments/\") && resource.name.extract(\"/objects/environments/{environment}/$folder/\") != \"\") || (api.getAttribute(\"storage.googleapis.com/objectListPrefix\", \"\").startsWith(\"environments/\") && api.getAttribute(\"storage.googleapis.com/objectListPrefix\", \"\").endsWith(\"/$folder/\"))'"
    } > "$env_condition"
    gcloud storage buckets add-iam-policy-binding "gs://$STATE_BUCKET" --member "serviceAccount:$(env_sa "$unit")" \
      --role roles/storage.objectAdmin --condition-from-file "$env_condition" >/dev/null
    echo "gom-environment-$unit: roles/storage.objectAdmin on gs://$STATE_BUCKET (environments/<environment>/$folder/ only)"
  }

  say "Environments: APIs"
  gcloud services enable sts.googleapis.com iamcredentials.googleapis.com iam.googleapis.com --project "$SHARED_PROJECT"
  for p in $ENVIRONMENT_PROJECTS; do
    gcloud services enable compute.googleapis.com dns.googleapis.com --project "$p"
  done

  say "Environments: workload identity pool $env_pool, provider $env_provider ($GITHUB_REPO, $ENVIRONMENTS_BRANCH)"
  if gcloud iam workload-identity-pools describe "$env_pool" --location global --project "$SHARED_PROJECT" >/dev/null 2>&1; then
    echo "pool exists"
  else
    gcloud iam workload-identity-pools create "$env_pool" --location global --project "$SHARED_PROJECT" \
      --display-name "GitHub Actions"
  fi
  if gcloud iam workload-identity-pools providers describe "$env_provider" --workload-identity-pool "$env_pool" \
       --location global --project "$SHARED_PROJECT" >/dev/null 2>&1; then
    echo "provider exists"
  else
    # Only this repository, and only runs of its one branch: a run from any
    # other branch or a fork is refused at the sign-in. Which workflow it is
    # (attribute.workflow_ref) then decides which service account.
    gcloud iam workload-identity-pools providers create-oidc "$env_provider" --workload-identity-pool "$env_pool" \
      --location global --project "$SHARED_PROJECT" --display-name "Environment workflows" \
      --issuer-uri "https://token.actions.githubusercontent.com" \
      --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref" \
      --attribute-condition "assertion.repository == '$GITHUB_REPO' && assertion.ref == 'refs/heads/$ENVIRONMENTS_BRANCH'"
  fi

  say "Environments: service accounts"
  env_account network environment-network.yml "Environment network workflow (GitHub Actions)"
  env_account dns environment-dns.yml "Environment DNS workflow (GitHub Actions)"
  env_account certs lets-encrypt.yml "Environment certificates workflow (GitHub Actions)"

  say "Environments: roles"
  for p in $ENVIRONMENT_PROJECTS; do
    gcloud projects add-iam-policy-binding "$p" --member "serviceAccount:$(env_sa network)" \
      --role roles/compute.networkAdmin --condition None >/dev/null
    echo "gom-environment-network: roles/compute.networkAdmin in $p"
    gcloud projects add-iam-policy-binding "$p" --member "serviceAccount:$(env_sa dns)" \
      --role roles/dns.admin --condition None >/dev/null
    echo "gom-environment-dns: roles/dns.admin in $p"
    # The certificates' DNS-01 challenge: record sets and their changes, and
    # reading the zone. Not zones themselves, and nothing else of Cloud DNS.
    if gcloud iam roles describe "$env_certs_role" --project "$p" >/dev/null 2>&1; then
      echo "role $env_certs_role exists in $p"
    else
      gcloud iam roles create "$env_certs_role" --project "$p" --title "Environment certificates: DNS-01 records" \
        --description "Write the Let's Encrypt challenge record in a Cloud DNS zone (gkemanager-bootstrap lets-encrypt.yml)" \
        --stage GA \
        --permissions dns.managedZones.get,dns.managedZones.list,dns.resourceRecordSets.list,dns.resourceRecordSets.get,dns.resourceRecordSets.create,dns.resourceRecordSets.update,dns.resourceRecordSets.delete,dns.changes.create,dns.changes.get,dns.changes.list >/dev/null
    fi
    gcloud projects add-iam-policy-binding "$p" --member "serviceAccount:$(env_sa certs)" \
      --role "projects/$p/roles/$env_certs_role" --condition None >/dev/null
    echo "gom-environment-certs: $env_certs_role (record sets only) in $p"
  done
  # The zone certificates: the secrets named <prefix>-dns-zone-certs in the
  # shared services project, and no other secret.
  {
    echo 'title: zone-certificates'
    echo 'description: Only the zone certificates (<prefix>-dns-zone-certs)'
    echo "expression: 'resource.name.endsWith(\"-dns-zone-certs\") || resource.name.extract(\"/secrets/{secret}/versions/\").endsWith(\"-dns-zone-certs\")'"
  } > "$env_condition"
  gcloud projects add-iam-policy-binding "$SHARED_PROJECT" --member "serviceAccount:$(env_sa certs)" \
    --role roles/secretmanager.admin --condition-from-file "$env_condition" >/dev/null
  echo "gom-environment-certs: roles/secretmanager.admin in $SHARED_PROJECT (the zone certificates only)"
  env_state network network
  env_state dns dns
  env_state certs lets-encrypt
  rm -f "$env_condition"
fi

say "Next"
cat <<EOF
Repository variables for this repo (Settings > Secrets and variables > Actions):
  CREATE_CLUSTER_STATE_BUCKET = $STATE_BUCKET
  SECRETS_PROJECT             = $SHARED_PROJECT
  CD_REPO                     = <owner>/<cd repo>
  CORE_STACK_REF              = <the core-stack tag>
And: Settings > Actions > General > Workflow permissions > Allow GitHub Actions
to create and approve pull requests (the create commits its record through one).

core-stack terraform/runners-gcp, role_bindings for the create (each cluster project,
and the shared services project):
EOF
for p in $CLUSTER_PROJECTS; do
  for r in roles/container.admin roles/iam.serviceAccountAdmin roles/iam.serviceAccountUser roles/resourcemanager.projectIamAdmin; do
    echo "  { project = \"$p\", role = \"$r\" },"
  done
done
for r in roles/secretmanager.admin roles/resourcemanager.projectIamAdmin; do
  echo "  { project = \"$SHARED_PROJECT\", role = \"$r\" },"
done
echo "and roles/storage.objectAdmin on gs://$STATE_BUCKET:"
echo "  gcloud storage buckets add-iam-policy-binding gs://$STATE_BUCKET --member serviceAccount:<runners SA> --role roles/storage.objectAdmin"

if [ "${ENVIRONMENTS:-}" = 1 ]; then
  cat <<EOF

Environments (environment-network.yml, environment-dns.yml, lets-encrypt.yml):
repository variables for this repo
  ENVIRONMENTS_WORKLOAD_IDENTITY_PROVIDER = projects/$shared_number/locations/global/workloadIdentityPools/$env_pool/providers/$env_provider
  ENVIRONMENTS_NETWORK_SERVICE_ACCOUNT    = $(env_sa network)
  ENVIRONMENTS_DNS_SERVICE_ACCOUNT        = $(env_sa dns)
  ENVIRONMENTS_CERTS_SERVICE_ACCOUNT      = $(env_sa certs)
Each is its own workflow's only, from $GITHUB_REPO, branch $ENVIRONMENTS_BRANCH. Then
copy environments/example-dev.json to environments/<environment>.json and run
environment-network, environment-dns and environment-cluster-file (README,
"Environments").
EOF
fi
