# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Both come from build/environment/network.auto.tfvars.json, written by
# scripts/environment.py tfvars --unit network from environments/<name>.json.

variable "environment" {
  description = "The validated environments/<name>.json, with the network's names filled in: the ones made here (create true) or the existing ones the file names (create false; all empty when it names none)."
  type = object({
    name    = string
    project = string
    region  = string
    network = object({
      create         = bool
      cidr           = string
      network        = string
      subnetwork     = string
      pods_range     = string
      services_range = string
    })
    nat = object({
      create = bool
    })
  })

  validation {
    condition     = !var.environment.nat.create || var.environment.network.network != ""
    error_message = "nat.create needs a network: created here, or named."
  }
}

variable "runtime" {
  description = "What the workflow knows: the cost label. Not used by this unit (networks, subnets, routers and NATs take no labels); the same shape as the dns unit's."
  type = object({
    cost_label_name  = string
    cost_label_value = string
  })
}
