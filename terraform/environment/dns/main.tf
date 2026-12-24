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
#   private_zone.create   the private zone, visible from the one network
#                         (the shared services file's: made by
#                         terraform/shared-services, or the existing one it
#                         names), which may be in another project. So the
#                         runner on the shared services subnet resolves every
#                         environment's names, and so does the network's
#                         inbound resolver. external-dns writes the clusters'
#                         records here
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
# Inbound forwarding (the door for DNS servers outside Google Cloud) is the
# network's, not a zone's: terraform/shared-services, resolver.create.
#
# Its own state, apart from shared services' and every cluster's. Destroy
# order: clusters, then this, then shared services. A zone that still holds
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
      # The network's own project: with Shared VPC, not the environment's.
      # Attaching a zone to a network in another project needs
      # dns.networks.bindPrivateDNSZone there (setup.sh gives this workflow's
      # service account roles/dns.admin on the network project).
      network_url = "projects/${var.environment.network_project}/global/networks/${var.environment.network}"
    }
  }
}
