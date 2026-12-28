# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# Config Connector's own identity on one GKE cluster: the operator that makes
# the cluster's node pools and workload identities from the CD repo
# (core-stack components/config-connector, namespaced mode, the nodepools
# namespace only).
#
# Its own state (identity-cnrm), run by the create (bootstrap-create-cluster.yml,
# after 1-cluster) and by bootstrap-cluster-identities.yml (mode create or
# update). Config Connector never changes this identity itself: it may not
# touch a service account that is not gom-*, and this one is cnrm-*.
#
#   cnrm-<cluster>          the Google service account (cut to 30 characters)
#   Workload Identity       for cnrm-system/cnrm-controller-manager-nodepools,
#                           the controller namespaced mode runs for nodepools
#   node pools              a custom role with the node pool calls and nothing
#                           else about any cluster (no cluster create, update
#                           or delete), and actAs on this cluster's node
#                           service account only
#   workload identities     a custom role to make, change and delete service
#                           accounts and their IAM policies, conditioned to
#                           gom-* accounts: gom-app-* it makes, gom-* shared
#                           ones it links (never cnrm-* or gke-*)
#
# The two custom roles are the cluster project's, made once by setup.sh as the
# operator (gomCnrmNodePools, gomCnrmAppAccounts): this unit only grants them,
# so whoever runs it needs no right to make roles. Until 23 Dec 2026 it made a
# pair per cluster (gomCnrmNodePools_<cluster>, gomCnrmAppAccounts_<cluster>).
# For a cluster from before: run setup.sh again first (it makes the project's
# two), then this unit. The old pair and its two grants are let go of here,
# not deleted (the "removed" blocks below; the grants have new names for the
# same reason, since a grant of another role is a replacement, and this unit
# may replace nothing): delete the old pair by hand once the run has passed,
# and its grants go with it.
#   their grants            Project IAM Admin conditioned so it may add or
#                           remove only the roles in grantable_roles (the
#                           "fixed list"; core-stack tools/cd_identities_gcp.py
#                           GRANTABLE_ROLES). Anything else needs an admin, or
#                           a workflow with more power.
# -----------------------------------------------------------------------------

provider "google" {
  project = var.cluster.project
}

locals {
  workload_pool = "${var.cluster.project}.svc.id.goog"

  # Made by setup.sh in every cluster project.
  nodepools_role    = "projects/${var.cluster.project}/roles/gomCnrmNodePools"
  app_accounts_role = "projects/${var.cluster.project}/roles/gomCnrmAppAccounts"

  # The roles Config Connector may grant on the project, and no others.
  grantable_roles = [
    "roles/storage.objectViewer",
    "roles/storage.objectUser",
    "roles/secretmanager.secretAccessor",
  ]
}

resource "google_service_account" "cnrm" {
  account_id   = replace(substr("cnrm-${var.cluster.name}", 0, 30), "/-+$/", "")
  display_name = "Config Connector on ${var.cluster.name}"
  description  = "GitOps Manager: node pools and workload identities of GKE cluster ${var.cluster.name}, from the CD repo."
}

# Namespaced mode: one controller per namespace, cnrm-controller-manager-<namespace>.
resource "google_service_account_iam_member" "workload_identity" {
  service_account_id = google_service_account.cnrm.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${local.workload_pool}[cnrm-system/cnrm-controller-manager-nodepools]"
}

# ------------------------------------------------------------------ node pools
# The role (setup.sh): container.clusters.get, container.clusters.update
# (node pool create, update and delete), container.operations.get and list.
resource "google_project_iam_member" "nodepools_project_role" {
  project = var.cluster.project
  role    = local.nodepools_role
  member  = "serviceAccount:${google_service_account.cnrm.email}"
}

# A node pool runs as the cluster's node service account (1-cluster): acting
# as it, and no other.
data "google_service_account" "nodes" {
  account_id = substr("gke-${var.cluster.name}-nodes", 0, 30)
}

resource "google_service_account_iam_member" "act_as_nodes" {
  service_account_id = data.google_service_account.nodes.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.cnrm.email}"
}

# ---------------------------------------------------------- workload identities
# The role (setup.sh): iam.serviceAccounts.create, delete, get, list, update,
# getIamPolicy and setIamPolicy.
#
# Creating names the project; everything else names the service account,
# which must be gom-*.
resource "google_project_iam_member" "app_accounts_project_role" {
  project = var.cluster.project
  role    = local.app_accounts_role
  member  = "serviceAccount:${google_service_account.cnrm.email}"
  condition {
    title       = "gom service accounts only"
    description = "Config Connector may create service accounts, and change only gom-* ones."
    expression  = "resource.type != 'iam.googleapis.com/ServiceAccount' || resource.name.extract('serviceAccounts/{account}@').startsWith('gom-')"
  }
}

# -------------------------------------------------------------- their grants
resource "google_project_iam_member" "grants" {
  project = var.cluster.project
  role    = "roles/resourcemanager.projectIamAdmin"
  member  = "serviceAccount:${google_service_account.cnrm.email}"
  condition {
    title       = "fixed list of roles"
    description = "Config Connector may grant and revoke only these roles on the project."
    expression  = "api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly([${join(", ", [for r in local.grantable_roles : "'${r}'"])}])"
  }
}

# ------------------------------------------------- the roles from before
# A state from before 23 Dec 2026 holds a pair of custom roles of the
# cluster's own, and their two grants. They are let go of, not deleted:
# nothing here may delete (NO_DESTROY), and whoever runs this need not be able
# to. Delete the roles by hand afterwards: gomCnrmNodePools_<cluster>,
# gomCnrmAppAccounts_<cluster> (the cluster's name with _ for -).
removed {
  from = google_project_iam_custom_role.nodepools

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_custom_role.app_accounts

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.nodepools

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.app_accounts

  lifecycle {
    destroy = false
  }
}
