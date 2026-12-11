# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Recorded in environments/<name>.outputs.json (scripts/environment.py record).
output "dns_name" {
  value = trimsuffix(var.environment.dns_name, ".")
}

output "public_zone" {
  description = "The public zone's Cloud DNS name: made here, or the existing one (empty: none)."
  value       = var.environment.public_zone.create ? google_dns_managed_zone.public[0].name : var.environment.public_zone.managed_zone
}

output "public_name_servers" {
  description = "Add these as NS records for the zone at the registrar or in the parent zone. Empty unless the public zone is made here."
  value       = var.environment.public_zone.create ? google_dns_managed_zone.public[0].name_servers : []
}

output "private_zone" {
  value = var.environment.private_zone.create ? google_dns_managed_zone.private[0].name : var.environment.private_zone.managed_zone
}
