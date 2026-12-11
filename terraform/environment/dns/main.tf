# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# An environment's Cloud DNS zones: <name>.gcp.<domain>, public and private with
# the same name (split horizon).
#
#   public_zone.create    the public zone. Its name servers (an output) must be
#                         added at the registrar or in the parent zone, by
#                         hand: nothing here can do that. Let's Encrypt's
#                         DNS-01 challenge is written here
#   private_zone.create   the private zone, visible from the environment's
#                         network (made by the network unit, or the existing
#                         one the file names). external-dns writes the
#                         clusters' records here
#
# Each switch off makes nothing; an existing zone the file names is only
# recorded, never read or changed.
#
# No identities here. On Google Cloud the create grants a cluster's workloads
# their roles directly, by Kubernetes service account (Workload Identity
# Federation for GKE; terraform/create-cluster/3-platform, "Workload Identity
# grants"): external-dns gets roles/dns.admin on the zone's project when its
# cluster is created, and there is no Google service account to make first.
#
# Inbound forwarding (a private resolver for on-premises networks) is not
# built.
#
# Its own state, apart from the network unit's and every cluster's. Destroy
# order: clusters, then this, then the network. A zone that still holds
# records other than its own NS and SOA is not deleted by Terraform, and
# environment-dns.yml refuses before trying.
# -----------------------------------------------------------------------------

provider "google" {
  project = var.environment.project
}

locals {
  labels = merge(
    {
      "gkemanager"  = "managed"
      "deployed-by" = "gitopsmanager"
      "managed-by"  = "terraform"
      "environment" = var.environment.name
    },
    var.runtime.cost_label_name == "" ? {} : { (lower(var.runtime.cost_label_name)) = lower(var.runtime.cost_label_value) },
  )
  fqdn = "${trimsuffix(var.environment.dns_name, ".")}."
}

resource "google_dns_managed_zone" "public" {
  count = var.environment.public_zone.create ? 1 : 0

  name        = var.environment.public_zone.managed_zone
  dns_name    = local.fqdn
  description = "Environment ${var.environment.name}: public zone"
  visibility  = "public"
  labels      = local.labels
}

resource "google_dns_managed_zone" "private" {
  count = var.environment.private_zone.create ? 1 : 0

  name        = var.environment.private_zone.managed_zone
  dns_name    = local.fqdn
  description = "Environment ${var.environment.name}: private zone"
  visibility  = "private"
  labels      = local.labels

  private_visibility_config {
    networks {
      network_url = "projects/${var.environment.project}/global/networks/${var.environment.network}"
    }
  }
}
