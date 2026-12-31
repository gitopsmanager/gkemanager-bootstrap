# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# terraform/lets-encrypt -- one wildcard certificate per zone
# -----------------------------------------------------------------------------
# Issues *.<zone> from Let's Encrypt via DNS-01 against the zone's public Cloud
# DNS zone and stores the result in the shared services project's Secret
# Manager, one secret per zone: gkemanagerzones-<prefix>-dns-zone-certs, which core-stack's
# zone certificate ExternalSecrets read on Google Cloud. Nothing here talks to
# Kubernetes.
#
# The Google Cloud port of eksmanager-bootstrap/terraform/lets-encrypt. Same
# certificate, same secret shape, same renewal rule. What differs:
#   - No assume-role hop. The identity running this (the environment workflows'
#     service account) holds Cloud DNS's role in the zone's project directly.
#   - Secret Manager names are bare (no "/"), as core-stack reads them on
#     Google Cloud: gkemanagerzones-<prefix>-dns-zone-certs, for /EKSManagerZones/...
#   - One state per environment, so one zone per run.
#
# Renewal is apply-driven: the provider reissues only when a certificate is
# inside min_days_remaining, so most runs change nothing.
#
# Rate limits worth knowing before changing anything here:
#   - 5 per week per IDENTICAL SAN set. Different zones never collide, so this
#     only bites when the same zone is reissued -- i.e. rebuilds. Point those
#     at staging.
#   - 50 per week per registered domain. If every zone is a subdomain of one
#     domain you own, that is the ceiling on NEW zones per week.
# -----------------------------------------------------------------------------

locals {
  # gkemanagerzones-<prefix>-dns-zone-certs, the prefix as written: prefixes
  # are lower-case letters, digits and dashes only (scripts/environment.py
  # refuses anything else).
  secret_names = {
    for k, z in var.hosted_zones :
    k => "gkemanagerzones-${z.dns_zone_prefix}-dns-zone-certs"
  }
}

# One ACME account per state. The key lives in state -- as does the
# certificate's private key -- so this state is as sensitive as the
# certificate itself.
resource "tls_private_key" "acme_account" {
  algorithm = "RSA"
  rsa_bits  = 4096
}

resource "acme_registration" "this" {
  account_key_pem = tls_private_key.acme_account.private_key_pem
  email_address   = var.acme_email
}

resource "acme_certificate" "wildcard" {
  for_each = var.hosted_zones

  account_key_pem = acme_registration.this.account_key_pem

  # Wildcard only. The apex is deliberately not included: both validate against
  # the same _acme-challenge.<zone> name, which then needs two TXT values
  # present at once. That works, but it is a needless second moving part when
  # nothing terminates TLS on the bare domain.
  common_name = "*.${each.value.public_dns_zone}"

  min_days_remaining = var.min_days_remaining

  # See variables.tf -- split-horizon makes the default resolvers unusable for
  # the pre-flight check.
  recursive_nameservers = var.public_resolvers

  dns_challenge {
    provider = "gcloud"

    config = {
      GCE_PROJECT = each.value.project

      # Explicit, never discovered. lego finds a zone by name otherwise, and
      # with public and private zones sharing a name it must not pick the
      # private one -- a record written there Let's Encrypt will never see.
      GCE_ZONE_ID = each.value.managed_zone

      # Cloud DNS takes a moment to serve a change on every name server.
      GCE_PROPAGATION_TIMEOUT = "300"
      GCE_POLLING_INTERVAL    = "10"
    }
  }
}

resource "google_secret_manager_secret" "wildcard" {
  for_each = var.hosted_zones

  # Keyed on the zone's prefix rather than its DNS name: the prefix is the
  # environment identity the rest of the system already uses (the cluster
  # file's zone_prefix), and it survives a zone being renamed.
  secret_id = local.secret_names[each.key]

  # managed-by = terraform marks the secret as this pipeline's: lets-encrypt.yml
  # never writes to a secret of this name without it (a certificate saved by
  # hand is not overwritten).
  labels = merge(
    {
      "gkemanager"  = "managed"
      "deployed-by" = "gitopsmanager"
      "managed-by"  = "terraform"
      "environment" = each.value.dns_zone_prefix
    },
    var.cost_label_name == "" ? {} : { (lower(var.cost_label_name)) = lower(var.cost_label_value) },
  )

  replication {
    auto {}
  }

  # The zone list is data rather than reviewed code, so a careless edit can
  # drop a zone. Without this, that silently destroys a live certificate.
  lifecycle {
    prevent_destroy = true
  }
}

resource "google_secret_manager_secret_version" "wildcard" {
  for_each = var.hosted_zones

  secret = google_secret_manager_secret.wildcard[each.key].id

  # Keys match a Kubernetes TLS secret exactly, and match the AWS and Azure
  # secrets, so core-stack's ExternalSecret maps them the same on every cloud.
  secret_data = jsonencode({
    # certificate_pem is the LEAF ONLY. Concatenating issuer_pem is not
    # optional: browsers tolerate a missing intermediate because they have it
    # cached from elsewhere, but Go, Java and C++ clients do not -- so a
    # leaf-only chain presents as "the web UI works but argocd login fails",
    # which sends you looking at gRPC rather than at the certificate.
    "tls.crt" = "${acme_certificate.wildcard[each.key].certificate_pem}${acme_certificate.wildcard[each.key].issuer_pem}"
    "tls.key" = acme_certificate.wildcard[each.key].private_key_pem

    # Kept for parity with the AWS and Azure secret shape. Not needed for
    # public trust: clients validate against ISRG Root X1 from their own
    # trust store.
    "ca.crt" = acme_certificate.wildcard[each.key].issuer_pem

    "not_after" = acme_certificate.wildcard[each.key].certificate_not_after
    "zone"      = each.value.public_dns_zone
    "prefix"    = each.value.dns_zone_prefix
  })

  # A version cannot be changed, so a renewal replaces it. The new one first:
  # Terraform's own order is destroy then create, and it destroys before it
  # has asked Let's Encrypt for the certificate. An error from Let's Encrypt
  # then left the secret with no version at all, and every cluster of the
  # zone without its certificate until the next run passed.
  lifecycle {
    create_before_destroy = true
  }
}
