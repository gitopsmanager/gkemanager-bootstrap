# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# Stage 0 of the create: the cluster's own subnet, in the one network.
#
# Only with the cluster file's network.create true (the file the create writes
# itself from an environment). With create false this stage makes nothing: the
# file names a subnet and a pods range that exist already.
#
#   the subnet   <cluster>, in the network's project and the cluster's region,
#                on the block's nodes range (a /23: about 500 addresses).
#                Private Google Access on, so private nodes reach Artifact
#                Registry and the Google APIs without the NAT
#   pods         a secondary range, <cluster>-pods (a /20: every node
#                takes a /24 of it for up to 110 pods, so 16 nodes)
#   services     a secondary range, <cluster>-services, on the cluster
#                file's network.services_cidr (the block's second /22 in a
#                file the create writes). A file without the key gets no
#                Services range here, and GKE then takes Services from its
#                own managed range (34.118.224.0/20)
#
# No control plane range: its private address comes from this subnet.
#
# With a network project apart from the cluster's (Shared VPC), the cluster
# project's two Google service agents get the use of this one subnet here
# (Compute Network User on the subnet, not on the network project): GKE's
# agent, which puts the cluster on it, and the Google APIs agent, which makes
# the nodes. A subnet that exists already (create false) is not touched: who
# may use it is its owner's to say.
#
# The block (a /19) was taken from the environment's range when the cluster
# file was written (scripts/environment.py cluster-file): no other cluster
# file holds it. The rest of the block is left free for a second pods range.
#
# The network is not made here: it is the shared services network
# (terraform/shared-services), or the existing one the shared services file
# names. With a network project apart from the cluster's (Shared VPC) the
# subnet is made in the network project; setup.sh has made that project a
# host, attached the cluster's project, and given GKE's agent its host role
# and the firewall rules there.
#
# Its own state, with the cluster's other stages.
# -----------------------------------------------------------------------------

provider "google" {
  project = var.cluster.network.project
}

locals {
  net = var.cluster.network
}

resource "google_compute_subnetwork" "this" {
  count = local.net.create ? 1 : 0

  name                     = local.net.subnetwork
  description              = "GKE cluster ${var.cluster.name} (gkemanager-bootstrap terraform/create-cluster/0-network)"
  network                  = "projects/${local.net.project}/global/networks/${local.net.network}"
  region                   = local.net.region
  ip_cidr_range            = local.net.nodes_cidr
  private_ip_google_access = true

  secondary_ip_range {
    range_name    = local.net.pods_range
    ip_cidr_range = local.net.pods_cidr
  }

  # A Services range of the cluster's own, when the cluster file holds
  # services_cidr (a file the create writes does).
  dynamic "secondary_ip_range" {
    for_each = local.net.services_cidr != "" ? [1] : []
    content {
      range_name    = local.net.services_range
      ip_cidr_range = local.net.services_cidr
    }
  }
}

# ---------------------------------------------------------- who may use it
# Shared VPC only (the network's project is not the cluster's), and only for
# the subnet made here.
locals {
  shared_vpc = local.net.create && local.net.project != var.cluster.project
}

data "google_project" "cluster" {
  count      = local.shared_vpc ? 1 : 0
  project_id = var.cluster.project
}

locals {
  subnet_users = local.shared_vpc ? {
    gke         = "serviceAccount:service-${data.google_project.cluster[0].number}@container-engine-robot.iam.gserviceaccount.com"
    google_apis = "serviceAccount:${data.google_project.cluster[0].number}@cloudservices.gserviceaccount.com"
  } : {}
}

resource "google_compute_subnetwork_iam_member" "users" {
  for_each = local.subnet_users

  project    = local.net.project
  region     = local.net.region
  subnetwork = google_compute_subnetwork.this[0].name
  role       = "roles/compute.networkUser"
  member     = each.value
}
