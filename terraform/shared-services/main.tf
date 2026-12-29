# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# Shared services, for someone starting from nothing: the ONE network every
# environment's clusters go on, its way out, its DNS door and the runner. A
# try-out, small and simple on purpose; not a production network design.
#
#   network.create    the VPC (custom mode, no default subnets) in the network
#                     project, and the shared services subnet in the region
#                     (the runner lives on it). Each cluster's own subnet is
#                     made later, by its create (terraform/create-cluster/
#                     0-network), on a block of its environment's range
#   nat.create        a Cloud Router and one Cloud NAT for the whole network in
#                     the region: the private nodes' way out, shared by every
#                     environment
#   resolver.create   inbound DNS forwarding on the network (a DNS server
#                     policy): Google reserves one address in each subnet, and
#                     a DNS server outside Google Cloud (over a VPN) forwards
#                     the environments' private zones to those addresses. The
#                     addresses are listed after the apply by the build's
#                     script (they are not Terraform's to read) and recorded
#   lets_encrypt.create  the certificate job: a Cloud Run job that issues and
#                     renews each environment's Let's Encrypt wildcard
#                     certificate, and a Cloud Scheduler job that runs it every
#                     week (lets_encrypt.schedule, UTC). As on Azure: the job
#                     does the work, lets-encrypt.yml only starts it. Its
#                     script and its Terraform are not in the definition: it
#                     fetches them from the state bucket (lets-encrypt/source/,
#                     put there by scripts/shared-services.sh), so a change to
#                     either needs no new job
#   runner.create     one GitHub Actions runner, always on: a Cloud Run worker
#                     pool with one instance, on the shared services subnet.
#                     It runs the cluster create, the core stack's install and
#                     the example app's deploy. One job at a time; nothing
#                     scales
#
# Each switch off makes nothing. With network.create false the file names an
# existing VPC and its subnet for shared services; the NAT, the resolver and
# the runner then go on those.
#
# One network, not one per environment: on Google Cloud a subnet can be shared
# out to other projects (Shared VPC), so the environments need no peering and
# one NAT serves all. With a network project apart from the shared services
# project, setup.sh has made it a Shared VPC host and attached the shared
# services and environment projects to it. With one project for everything
# nothing is shared out, and this is the same.
#
# Shared out, the runner needs the use of the shared services subnet: Cloud
# Run's service agent of the shared services project gets Compute Network
# User on that one subnet here (not on the network project), when this unit
# makes the subnet. A subnet that exists already is its owner's to share.
#
# The runner. Two containers, as GitOps Manager's own runners:
#   register   the only one given the runner GitHub App's key (the secret
#              gom-runner-github-app, scripts/create-apps.sh): it writes a
#              fresh one-job configuration whenever the runner has taken the
#              last one (core-stack's terraform/runners-scripts/register.sh)
#   runner     takes the configuration, runs ONE job and exits; Cloud Run
#              starts it again (run-runner.sh)
# Both run as the one service account setup.sh makes with RUNNER=1, which may
# create clusters, write secrets and push to the registry: a broad identity,
# for a try-out. Any workflow of the GitHub organization that asks for the
# runner's labels runs as it.
#
# Its way out: requests to private addresses go through the network (the
# clusters' Argo CD); everything else leaves through Cloud Run itself, not the
# NAT, so the runner works with nat.create false too.
#
# No firewall rules: a custom-mode VPC denies all ingress and allows all
# egress, and GKE adds the rules its clusters need.
#
# Its own state. Destroy order: clusters, each environment's dns, then this
# (scripts/shared-services.sh refuses otherwise). After a destroy of the runner,
# Google holds the subnet's addresses for an hour or two: a destroy of the
# network straight after may have to be run again later.
# -----------------------------------------------------------------------------

provider "google" {
  project = var.shared.project
  region  = var.shared.region
}

locals {
  net     = var.shared.network
  runner  = var.shared.runner
  network = "projects/${var.shared.network_project}/global/networks/${local.net.network}"
  subnet  = "projects/${var.shared.network_project}/regions/${var.shared.region}/subnetworks/${local.net.subnetwork}"

  labels = merge(
    {
      "gkemanager"  = "managed"
      "deployed-by" = "gitopsmanager"
      "managed-by"  = "terraform"
    },
    var.runtime.cost_label_name == "" ? {} : { (lower(var.runtime.cost_label_name)) = lower(var.runtime.cost_label_value) },
  )
}

# ------------------------------------------------------------------ network
resource "google_compute_network" "this" {
  count = local.net.create ? 1 : 0

  project                 = var.shared.network_project
  name                    = local.net.network
  description             = "Shared services and every environment (gkemanager-bootstrap terraform/shared-services)"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "shared" {
  count = local.net.create ? 1 : 0

  project                  = var.shared.network_project
  name                     = local.net.subnetwork
  description              = "Shared services: the runner"
  network                  = google_compute_network.this[0].id
  region                   = var.shared.region
  ip_cidr_range            = local.net.cidr
  private_ip_google_access = true
}

# ---------------------------------------------------------------------- NAT
# One for the network: every subnet and range in the region (the clusters'
# subnets as they are added), addresses allocated by Google.
resource "google_compute_router" "nat" {
  count = var.shared.nat.create ? 1 : 0

  project     = var.shared.network_project
  name        = "${var.shared.name}-nat-router"
  description = "Cloud NAT of the shared network"
  network     = local.network
  region      = var.shared.region

  depends_on = [google_compute_network.this]
}

resource "google_compute_router_nat" "this" {
  count = var.shared.nat.create ? 1 : 0

  project                            = var.shared.network_project
  name                               = "${var.shared.name}-nat"
  router                             = google_compute_router.nat[0].name
  region                             = var.shared.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"

  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}

# ----------------------------------------------------------------- resolver
# Inbound forwarding: the network answers DNS queries that arrive from outside
# Google Cloud (over a VPN or Interconnect) at one address in each subnet,
# with what the network itself sees: every private zone attached to it.
resource "google_dns_policy" "inbound" {
  count = var.shared.resolver.create ? 1 : 0

  project                   = var.shared.network_project
  name                      = "${var.shared.name}-inbound-dns"
  description               = "Inbound DNS forwarding: on-premises DNS servers forward the environments' private zones here"
  enable_inbound_forwarding = true

  networks {
    network_url = local.network
  }

  depends_on = [google_compute_network.this, google_compute_subnetwork.shared]
}

# ------------------------------------------------- the runner on the subnet
# Shared VPC only (the network's project is not the shared services project),
# and only for the subnet made here: Cloud Run's service agent puts the worker
# pool's instance on it.
locals {
  runner_on_host_subnet = local.runner.create && local.net.create && var.shared.network_project != var.shared.project
}

data "google_project" "shared" {
  count      = local.runner_on_host_subnet ? 1 : 0
  project_id = var.shared.project
}

resource "google_compute_subnetwork_iam_member" "cloud_run" {
  count = local.runner_on_host_subnet ? 1 : 0

  project    = var.shared.network_project
  region     = var.shared.region
  subnetwork = google_compute_subnetwork.shared[0].name
  role       = "roles/compute.networkUser"
  member     = "serviceAccount:service-${data.google_project.shared[0].number}@serverless-robot-prod.iam.gserviceaccount.com"
}

# ------------------------------------------------------------------- runner
locals {
  # Scripts carried in the definition, LF only.
  scripts      = var.runtime.runner_scripts_dir
  register_b64 = local.runner.create ? base64encode(replace(file("${local.scripts}/register.sh"), "\r\n", "\n")) : ""
  runner_b64   = local.runner.create ? base64encode(replace(file("${local.scripts}/run-runner.sh"), "\r\n", "\n")) : ""
  run_script   = "printf %s \"$GOM_SCRIPT\" | base64 -d > /tmp/gom.sh && exec bash /tmp/gom.sh"
  jit_file     = "/jit/config"

  # What workflows on the runner read: the cloud, and where its secrets are
  # (k8s-deploy finds Argo CD's password and the CD App there).
  runner_env = {
    GOM_CLOUD             = "gcp"
    GOM_SECRETS_PROJECT   = var.shared.project
    GOOGLE_CLOUD_PROJECT  = var.shared.project
    CLOUDSDK_CORE_PROJECT = var.shared.project
  }
}

resource "google_cloud_run_v2_worker_pool" "runner" {
  count = local.runner.create ? 1 : 0

  name                = "${var.shared.name}-runner"
  location            = var.shared.region
  launch_stage        = "GA"
  deletion_protection = false
  labels              = local.labels

  # One instance, always: Cloud Run cannot protect an instance that is running
  # a job from a scale-in, so nothing scales.
  scaling {
    scaling_mode          = "MANUAL"
    manual_instance_count = 1
  }

  template {
    service_account = var.runtime.runner_service_account
    labels          = local.labels

    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = local.network
        subnetwork = local.subnet
      }
    }

    volumes {
      name = "jit"
      empty_dir {
        medium     = "MEMORY"
        size_limit = "1Mi"
      }
    }

    # The sidecar: registers each runner; the only container given the key.
    containers {
      name    = "register"
      image   = var.runtime.runner_image
      command = ["bash", "-c", local.run_script]
      resources {
        limits = { cpu = "1", memory = "512Mi" }
      }
      env {
        name  = "GOM_SCRIPT"
        value = local.register_b64
      }
      env {
        name  = "REGISTER_LOOP"
        value = "1"
      }
      env {
        name = "APP_SECRET_JSON"
        value_source {
          secret_key_ref {
            secret  = "projects/${var.shared.project}/secrets/${local.runner.app_secret}"
            version = "latest"
          }
        }
      }
      env {
        name  = "RUNNER_LABELS"
        value = local.runner.labels
      }
      env {
        # The organization's Default runner group.
        name  = "RUNNER_GROUP_ID"
        value = "1"
      }
      env {
        name  = "RUNNER_PREFIX"
        value = "${var.shared.name}-runner"
      }
      env {
        name  = "JIT_FILE"
        value = local.jit_file
      }
      volume_mounts {
        name       = "jit"
        mount_path = "/jit"
      }
    }

    containers {
      name    = "runner"
      image   = var.runtime.runner_image
      command = ["bash", "-c", local.run_script]
      resources {
        limits = { cpu = local.runner.cpu, memory = local.runner.memory }
      }
      env {
        name  = "GOM_SCRIPT"
        value = local.runner_b64
      }
      env {
        name  = "JIT_FILE"
        value = local.jit_file
      }
      dynamic "env" {
        for_each = local.runner_env
        content {
          name  = env.key
          value = env.value
        }
      }
      volume_mounts {
        name       = "jit"
        mount_path = "/jit"
      }
    }
  }

  lifecycle {
    ignore_changes = [client, client_version]
  }

  depends_on = [google_compute_subnetwork.shared, google_compute_subnetwork_iam_member.cloud_run]
}

# ------------------------------------------------------- the certificate job
# Runs as its own narrow service account (setup.sh: the challenge records in
# the environments' public zones, the gkemanagerzones-<prefix>-dns-zone-certs secrets, and its
# own folders of the state bucket). Started for one environment by
# lets-encrypt.yml (ENVIRONMENT), or for every environment that has asked for
# a certificate by the schedule (no ENVIRONMENT). No network: it reaches Let's
# Encrypt and the Google APIs from Cloud Run itself.
locals {
  le        = var.shared.lets_encrypt
  le_name   = "${var.shared.name}-lets-encrypt"
  le_source = "gs://${var.runtime.state_bucket}/lets-encrypt/source"
  le_run    = "mkdir -p /tmp/gom-lets-encrypt && gcloud storage cp --recursive \"${local.le_source}/*\" /tmp/gom-lets-encrypt/ && exec bash /tmp/gom-lets-encrypt/scripts/lets-encrypt-job.sh"
}

resource "google_cloud_run_v2_job" "lets_encrypt" {
  count = local.le.create ? 1 : 0

  name                = local.le_name
  location            = var.shared.region
  deletion_protection = false
  labels              = local.labels

  template {
    labels = local.labels

    template {
      service_account = var.runtime.lets_encrypt_service_account
      # One try: a failed issue is looked at, not repeated against Let's
      # Encrypt's rate limits.
      max_retries = 0
      timeout     = "2700s"

      containers {
        image   = var.runtime.runner_image
        command = ["bash", "-c"]
        args    = [local.le_run]

        env {
          name  = "STATE_BUCKET"
          value = var.runtime.state_bucket
        }
        env {
          name  = "SECRETS_PROJECT"
          value = var.shared.project
        }
        env {
          name  = "CLOUDSDK_CORE_PROJECT"
          value = var.shared.project
        }

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [client, client_version]
  }
}

# The schedule starts the job as the job's own service account, which may do
# that and nothing else to it.
resource "google_cloud_run_v2_job_iam_member" "lets_encrypt_schedule" {
  count = local.le.create ? 1 : 0

  project  = var.shared.project
  location = var.shared.region
  name     = google_cloud_run_v2_job.lets_encrypt[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.runtime.lets_encrypt_service_account}"
}

resource "google_cloud_scheduler_job" "lets_encrypt" {
  count = local.le.create ? 1 : 0

  name        = local.le_name
  region      = var.shared.region
  description = "Weekly: renew every environment's Let's Encrypt certificate that is inside its renewal window"
  schedule    = local.le.schedule
  time_zone   = "Etc/UTC"

  retry_config {
    retry_count = 0
  }

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.shared.project}/locations/${var.shared.region}/jobs/${google_cloud_run_v2_job.lets_encrypt[0].name}:run"
    body        = base64encode("{}")
    headers = {
      "Content-Type" = "application/json"
    }

    oauth_token {
      service_account_email = var.runtime.lets_encrypt_service_account
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.lets_encrypt_schedule]
}
