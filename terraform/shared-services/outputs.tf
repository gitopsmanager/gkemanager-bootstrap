# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Recorded in shared-services/shared-services.outputs.json
# (scripts/environment.py shared-record).
output "network" {
  description = "The VPC's name: made here, or the existing one."
  value       = local.net.network
}

output "network_project" {
  value = var.shared.network_project
}

output "subnetwork" {
  description = "The shared services subnet's name: made here, or the existing one."
  value       = local.net.subnetwork
}

output "nat_router" {
  description = "The Cloud Router holding the NAT; empty when nat.create is false."
  value       = var.shared.nat.create ? google_compute_router.nat[0].name : ""
}

output "resolver_policy" {
  description = "The DNS server policy that turns on inbound forwarding; empty when resolver.create is false. The addresses to forward to are not known to Terraform: the workflow lists them."
  value       = var.shared.resolver.create ? google_dns_policy.inbound[0].name : ""
}

output "runner_worker_pool" {
  description = "The runner's Cloud Run worker pool; empty when runner.create is false."
  value       = var.shared.runner.create ? google_cloud_run_v2_worker_pool.runner[0].name : ""
}

output "lets_encrypt_job" {
  description = "The certificate job (empty without lets_encrypt.create)."
  value       = local.le.create ? google_cloud_run_v2_job.lets_encrypt[0].name : ""
}
