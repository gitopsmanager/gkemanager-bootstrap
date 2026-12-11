# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Recorded in environments/<name>.outputs.json (scripts/environment.py record),
# which environment-dns.yml and environment-cluster-file.yml read.
output "network" {
  description = "The VPC's name: made here, or the existing one."
  value       = local.net.create ? google_compute_network.this[0].name : local.net.network
}

output "subnetwork" {
  value = local.net.create ? google_compute_subnetwork.this[0].name : local.net.subnetwork
}

output "pods_range" {
  value = local.net.pods_range
}

output "services_range" {
  value = local.net.services_range
}

output "nodes_cidr" {
  description = "Empty for an existing network."
  value       = local.nodes_cidr
}

output "pods_cidr" {
  value = local.pods_cidr
}

output "services_cidr" {
  value = local.services_cidr
}

output "nat_router" {
  description = "The Cloud Router holding the NAT; empty when nat.create is false."
  value       = var.environment.nat.create ? google_compute_router.nat[0].name : ""
}
