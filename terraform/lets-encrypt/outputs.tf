# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0

# Names only. Never output certificate_pem or private_key_pem: outputs are
# printed in the workflow's log.
output "secret_names" {
  description = "Secret Manager secret holding each zone's wildcard, keyed by prefix."
  value       = { for k, v in google_secret_manager_secret.wildcard : k => v.secret_id }
}

output "certificate_expiry" {
  description = <<-EOT
    Expiry per zone. Worth reading in the log after each run -- it is the
    cheapest confirmation that renewal is actually happening.
  EOT
  value       = { for k, v in acme_certificate.wildcard : k => v.certificate_not_after }
}
