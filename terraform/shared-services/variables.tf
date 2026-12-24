# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# Both come from build/environment/shared-services.auto.tfvars.json, written
# by scripts/environment.py shared-tfvars from
# shared-services/shared-services.json.

variable "shared" {
  description = "The validated shared-services/shared-services.json, with the network's names filled in: the ones made here (network.create true) or the existing ones the file names."
  type = object({
    name            = string
    project         = string
    network_project = string
    region          = string
    network = object({
      create     = bool
      network    = string
      subnetwork = string
      cidr       = string
    })
    nat = object({
      create = bool
    })
    resolver = object({
      create = bool
    })
    lets_encrypt = object({
      create   = bool
      schedule = string
    })
    runner = object({
      create     = bool
      github_org = string
      labels     = string
      cpu        = string
      memory     = string
      app_secret = string
    })
  })

  validation {
    condition     = !var.shared.network.create || var.shared.network.cidr != ""
    error_message = "network.create needs network.cidr: the shared services subnet's range."
  }
}

variable "runtime" {
  description = "What the workflow knows: the cost label (empty name: none), and for the runner its image (in Artifact Registry; setup.sh copies it there), the service account it runs as (setup.sh with RUNNER=1 makes it) and the folder holding register.sh and run-runner.sh (core-stack's terraform/runners-scripts, checked out by the workflow). The three are empty when runner.create is false."
  type = object({
    cost_label_name        = string
    cost_label_value       = string
    runner_image           = string
    runner_service_account = string
    runner_scripts_dir     = string
    # The certificate job: who it runs as (setup.sh makes it) and the state
    # bucket its script, its Terraform and each environment's request are in.
    lets_encrypt_service_account = string
    state_bucket                 = string
  })

  validation {
    condition     = !var.shared.lets_encrypt.create || (var.runtime.runner_image != "" && var.runtime.lets_encrypt_service_account != "" && var.runtime.state_bucket != "")
    error_message = "lets_encrypt.create needs runtime.runner_image (the job runs in it), runtime.lets_encrypt_service_account and runtime.state_bucket."
  }

  validation {
    condition     = !var.shared.runner.create || (var.runtime.runner_image != "" && var.runtime.runner_service_account != "" && var.runtime.runner_scripts_dir != "")
    error_message = "runner.create needs runtime.runner_image, runtime.runner_service_account and runtime.runner_scripts_dir."
  }
}
