# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Both come from build/create-cluster/create.auto.tfvars.json, written by
# scripts/create_cluster.py prepare. Every stage takes the same two.

variable "cluster" {
  description = "The validated clusters/<name>.json."
  type = object({
    name               = string
    project            = string
    location           = string
    zone_prefix        = string
    dns_zone           = string
    kubernetes_version = string
    # As scripts/create_cluster.py prepare fills it in. create true: the
    # subnet and its pods range are made by stage 0-network, from the
    # cluster's block (nodes_cidr, pods_cidr). create false: they exist.
    # project is the network's (a Shared VPC host project; else the
    # cluster's). services_range and master_cidr are empty unless the file
    # names them: GKE then takes Services from its own managed range and the
    # control plane's private address from the subnet.
    network = object({
      create         = bool
      project        = string
      network        = string
      subnetwork     = string
      pods_range     = string
      services_range = string
      master_cidr    = string
      region         = string
      block          = string
      nodes_cidr     = string
      pods_cidr      = string
      services_cidr  = string
    })
    node_pools = map(object({
      machine_type = string
      count        = number
      disk_size    = number
      spot         = bool
    }))
    global_namespaces = list(string)
    # The cluster file's maintenance (or its defaults), worked out by prepare
    # as GKE takes a window: the first opening and the weekly recurrence, in
    # UTC.
    maintenance = object({
      start_time     = string
      end_time       = string
      recurrence     = string
      minor_upgrades = bool
    })
  })
}

variable "runtime" {
  description = "What the workflow knows: the shared services project (the secrets), the Cloud DNS zone's project, the CD repo, the core-stack checkout, the cost label."
  type = object({
    secrets_project  = string
    dns_project      = string
    cd_repo_url      = string
    core_stack_dir   = string
    cost_label_name  = string
    cost_label_value = string
  })
}

variable "deletion_protection" {
  description = "Terraform refuses to delete the cluster while this is true. Only bootstrap-destroy-cluster.yml sets it false (TF_VAR_deletion_protection), just before the delete."
  type        = bool
  default     = true
}
