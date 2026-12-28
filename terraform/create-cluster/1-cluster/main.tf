# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# Stage 1: the GKE cluster, without nodes (2-nodepools adds them).
#
#   the cluster          on its subnet in the one network (made by 0-network,
#                        or the existing one the cluster file names),
#                        VPC-native: pods on the subnet's secondary range.
#                        The network may be in another project (Shared VPC):
#                        it and the subnet are named by their full paths.
#                        Private nodes; the control plane reached through its
#                        DNS-based endpoint, which IAM guards, so a runner
#                        needs no route into the VPC
#   services             the subnet's secondary range the cluster file
#                        names or stage 0-network made (<cluster>-services);
#                        with none, GKE's own managed range (34.118.224.0/20)
#   control plane        its private address comes from the cluster's subnet
#                        (Private Service Connect), unless the cluster file
#                        names a /28 of its own (master_cidr)
#   pods per node        GKE's default, 110: each node takes a /24 of the
#                        pods range
#   release channel      REGULAR: GKE keeps the control plane and the nodes
#                        patched (node auto-upgrade is on, 2-nodepools)
#   maintenance          GKE upgrades by itself only in the cluster file's
#                        window (maintenance: days, start_utc, hours; UTC;
#                        Saturdays unless the file says). minor_upgrades
#                        false keeps it to patches: the Kubernetes minor then
#                        moves when it is upgraded by hand, or at the minor's
#                        end of support
#   Workload Identity    <project>.svc.id.goog: pods act as Google identities
#                        (External Secrets, external-dns; 3-platform grants)
#   node service account minimal: logs, metrics, image pulls; not the
#                        default compute account, which is Editor
# -----------------------------------------------------------------------------

provider "google" {
  project = var.cluster.project
}

locals {
  labels = merge(
    {
      "gkemanager"  = "managed"
      "deployed-by" = "gitopsmanager"
      "managed-by"  = "terraform"
      "environment" = var.cluster.zone_prefix
    },
    var.runtime.cost_label_name == "" ? {} : { (lower(var.runtime.cost_label_name)) = lower(var.runtime.cost_label_value) },
  )
  workload_pool = "${var.cluster.project}.svc.id.goog"

  net        = var.cluster.network
  network    = "projects/${local.net.project}/global/networks/${local.net.network}"
  subnetwork = "projects/${local.net.project}/regions/${local.net.region}/subnetworks/${local.net.subnetwork}"
}

# The newest GKE version of the cluster file's minor in this location.
data "google_container_engine_versions" "this" {
  location       = var.cluster.location
  version_prefix = "${var.cluster.kubernetes_version}."
}

# ------------------------------------------------------- node service account
resource "google_service_account" "nodes" {
  account_id   = substr("gke-${var.cluster.name}-nodes", 0, 30)
  display_name = "GKE nodes of ${var.cluster.name}"
}

resource "google_project_iam_member" "nodes" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/monitoring.viewer",
    "roles/stackdriver.resourceMetadata.writer",
    "roles/artifactregistry.reader",
  ])
  project = var.cluster.project
  role    = each.value
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

# Images kept in the shared services project's Artifact Registry (the example
# app that core-stack's install deploys is pushed there): the nodes may pull
# them. Nothing when the cluster is in the shared services project itself,
# where the grant above already covers it.
resource "google_project_iam_member" "nodes_shared_registry" {
  count = var.runtime.secrets_project != var.cluster.project ? 1 : 0

  project = var.runtime.secrets_project
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

# ------------------------------------------------------------------ cluster
resource "google_container_cluster" "this" {
  name     = var.cluster.name
  location = var.cluster.location

  network    = local.network
  subnetwork = local.subnetwork

  min_master_version = data.google_container_engine_versions.this.latest_master_version

  # Node pools are 2-nodepools' own resources: the default pool goes at once.
  remove_default_node_pool = true
  initial_node_count       = 1
  node_config {
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  # New GKE projects are blocked from UNSPECIFIED (no release channel).
  release_channel {
    channel = "REGULAR"
  }

  ip_allocation_policy {
    cluster_secondary_range_name = local.net.pods_range
    # Null when the cluster file has no Services range: GKE's managed range.
    services_secondary_range_name = local.net.services_range != "" ? local.net.services_range : null
  }

  private_cluster_config {
    enable_private_nodes = true
    # Left out: the control plane's private address is taken from the
    # cluster's subnet.
    master_ipv4_cidr_block = local.net.master_cidr != "" ? local.net.master_cidr : null
  }

  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }
  }

  workload_identity_config {
    workload_pool = local.workload_pool
  }

  addons_config {
    gce_persistent_disk_csi_driver_config {
      enabled = true
    }
    http_load_balancing {
      disabled = false
    }
  }

  # When GKE may upgrade the cluster by itself: its channel's patches, and
  # the next minor. Node pools follow the cluster's window. An upgrade started
  # by hand does not wait for it, and Google may act outside it for a critical
  # fix or at a version's end of support.
  maintenance_policy {
    recurring_window {
      start_time = var.cluster.maintenance.start_time
      end_time   = var.cluster.maintenance.end_time
      recurrence = var.cluster.maintenance.recurrence
    }

    # minor_upgrades false: patches only. The exclusion follows the cluster's
    # minor to its end of support, so it has no date to keep; a release
    # channel is what allows its scope.
    dynamic "maintenance_exclusion" {
      for_each = var.cluster.maintenance.minor_upgrades ? [] : [1]
      content {
        exclusion_name = "no-minor-upgrades"
        start_time     = "2026-01-01T00:00:00Z"
        exclusion_options {
          scope             = "NO_MINOR_UPGRADES"
          end_time_behavior = "UNTIL_END_OF_SUPPORT"
        }
      }
    }
  }

  resource_labels = local.labels
  # On, always, but for the cluster's destroy, which turns it off just before
  # it deletes the cluster (bootstrap-destroy-cluster.yml).
  deletion_protection = var.deletion_protection

  lifecycle {
    # Versions move by the upgrade, not by a re-run of the create; the default
    # pool's settings only matter for the moment it exists.
    ignore_changes = [min_master_version, node_config, initial_node_count]
  }

  depends_on = [google_project_iam_member.nodes]
}
