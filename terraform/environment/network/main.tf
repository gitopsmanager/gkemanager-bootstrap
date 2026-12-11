# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# An environment's network: what terraform/create-cluster/1-cluster expects to
# find, for someone starting from nothing.
#
#   network.create   the VPC (custom mode, no default subnets) and one subnet
#                    in the environment's region, with the two secondary
#                    ranges GKE needs: pods and services. Private Google
#                    Access on, so private nodes reach Artifact Registry and
#                    the Google APIs without the NAT
#   nat.create       a Cloud Router and one Cloud NAT for the whole network in
#                    that region: the private nodes' way out. On the network
#                    made here, or on the existing one the file names
#
# Each switch off makes nothing: with both off this unit has no resources and
# only passes the named network through to its outputs.
#
# The ranges are carved from network.cidr (10.20.0.0/16 shown):
#   nodes      the first sixteenth    10.20.0.0/20
#   services   the second sixteenth   10.20.16.0/20
#   pods       the upper half         10.20.128.0/17
# The control plane's /28 (the cluster file's network.master_cidr) is outside
# the VPC's ranges and is the cluster's, not made here.
#
# No firewall rules: a custom-mode VPC denies all ingress and allows all egress,
# and GKE adds the rules its clusters need.
#
# Its own state, apart from the dns unit's and every cluster's, so it can be
# changed or destroyed alone. Destroy order: clusters, then dns, then this
# (environment-network.yml refuses otherwise).
# -----------------------------------------------------------------------------

provider "google" {
  project = var.environment.project
  region  = var.environment.region
}

locals {
  net = var.environment.network

  nodes_cidr    = local.net.create ? cidrsubnet(local.net.cidr, 4, 0) : ""
  services_cidr = local.net.create ? cidrsubnet(local.net.cidr, 4, 1) : ""
  pods_cidr     = local.net.create ? cidrsubnet(local.net.cidr, 1, 1) : ""
}

# ------------------------------------------------------------------ network
resource "google_compute_network" "this" {
  count = local.net.create ? 1 : 0

  name                    = local.net.network
  description             = "Environment ${var.environment.name} (gkemanager-bootstrap terraform/environment/network)"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "this" {
  count = local.net.create ? 1 : 0

  name                     = local.net.subnetwork
  description              = "GKE nodes of environment ${var.environment.name}"
  network                  = google_compute_network.this[0].id
  region                   = var.environment.region
  ip_cidr_range            = local.nodes_cidr
  private_ip_google_access = true

  secondary_ip_range {
    range_name    = local.net.pods_range
    ip_cidr_range = local.pods_cidr
  }

  secondary_ip_range {
    range_name    = local.net.services_range
    ip_cidr_range = local.services_cidr
  }
}

# ---------------------------------------------------------------------- NAT
# One for the network: every subnet and range in the region, addresses
# allocated by Google. On an existing network, the network is found by name.
data "google_compute_network" "existing" {
  count = var.environment.nat.create && !local.net.create ? 1 : 0

  name = local.net.network
}

locals {
  nat_network = (
    local.net.create ? google_compute_network.this[0].id :
    var.environment.nat.create ? data.google_compute_network.existing[0].id : ""
  )
}

resource "google_compute_router" "nat" {
  count = var.environment.nat.create ? 1 : 0

  name        = "${var.environment.name}-nat-router"
  description = "Cloud NAT of environment ${var.environment.name}"
  network     = local.nat_network
  region      = var.environment.region
}

resource "google_compute_router_nat" "this" {
  count = var.environment.nat.create ? 1 : 0

  name                               = "${var.environment.name}-nat"
  router                             = google_compute_router.nat[0].name
  region                             = var.environment.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"

  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}
