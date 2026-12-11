# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# All from build/environment/lets-encrypt.auto.tfvars.json, written by
# scripts/environment.py lets-encrypt-tfvars.

variable "secrets_project" {
  type        = string
  description = "The shared services project: Secret Manager holds the certificate secrets there, where External Secrets reads them."
}

variable "acme_email" {
  type        = string
  description = <<-EOT
    Registration contact for the ACME account: Let's Encrypt's notices about
    the account and its service. Not an expiry warning -- Let's Encrypt stopped
    sending those in 2025.
  EOT
}

variable "acme_use_staging" {
  type        = bool
  default     = false
  description = <<-EOT
    Point at Let's Encrypt staging. Certificates chain to an untrusted root,
    so browsers warn and gRPC clients (including the Argo CD CLI) fail
    outright with no click-through -- staging proves the issuance path,
    not the trust experience.
  EOT
}

variable "min_days_remaining" {
  type        = number
  default     = 30
  description = <<-EOT
    Renew when the certificate has fewer than this many days left. Against a
    90-day Let's Encrypt certificate, a run from day 60 on reissues; a run
    before that changes nothing.
  EOT
}

variable "hosted_zones" {
  description = <<-EOT
    The zones to issue for, keyed by prefix: one per state here (the
    environment's), a map as on AWS and Azure.

    managed_zone is the PUBLIC zone's Cloud DNS name, recorded by
    environment-dns.yml, and is given to the challenge explicitly: the public
    and private zones share a DNS name, and a zone found by name could be the
    private one, whose TXT records Let's Encrypt can never see.
  EOT

  type = map(object({
    dns_zone_prefix = string
    public_dns_zone = string
    project         = string
    managed_zone    = string
  }))
}

variable "public_resolvers" {
  type        = list(string)
  default     = ["8.8.8.8:53", "1.1.1.1:53"]
  description = <<-EOT
    Resolvers used for the DNS-01 pre-flight check. Must be public, so the
    pre-check sees what the CA will see: the challenge record is written to
    the public zone, and a resolver that answers from the private zone of the
    same name would never find it.
  EOT
}

variable "cost_label_name" {
  type        = string
  default     = ""
  description = "Optional: a cost label on the secrets (empty: none)."
}

variable "cost_label_value" {
  type    = string
  default = ""
}
