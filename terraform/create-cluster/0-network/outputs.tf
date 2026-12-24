# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
output "subnetwork" {
  description = "The cluster's subnet: made here, or the existing one the cluster file names."
  value       = local.net.create ? google_compute_subnetwork.this[0].name : local.net.subnetwork
}

output "pods_range" {
  value = local.net.pods_range
}

output "created" {
  value = local.net.create
}
