# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Both come from build/environment/dns.auto.tfvars.json, written by
# scripts/environment.py tfvars --unit dns from environments/<name>.json and
# the network shared-services/shared-services.json describes.

variable "environment" {
  description = "The validated environments/<name>.json, as this unit reads it: the zone's DNS name (<name>.gcp.<domain>), each zone's switch and Cloud DNS name, and the network the private zone is attached to (its name and its project; both empty without a private zone)."
  type = object({
    name     = string
    project  = string
    dns_name = string
    public_zone = object({
      create       = bool
      managed_zone = string
    })
    private_zone = object({
      create       = bool
      managed_zone = string
    })
    network         = string
    network_project = string
  })

  validation {
    condition     = !var.environment.private_zone.create || var.environment.network != ""
    error_message = "private_zone.create needs a network to attach the zone to: the shared services file's."
  }
}

variable "runtime" {
  description = "What the workflow knows: the cost label (empty name: none)."
  type = object({
    cost_label_name  = string
    cost_label_value = string
  })
}
