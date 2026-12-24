# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# -----------------------------------------------------------------------------
# terraform/lets-encrypt -- providers and backend
# -----------------------------------------------------------------------------
# Its own root module with its own state per environment
# (gs://<CREATE_CLUSTER_STATE_BUCKET>/environments/<environment>/lets-encrypt/),
# apart from the network's, the zones' and every cluster's: a certificate run
# can reach certificates and their secrets and nothing else.
#
# The state holds the ACME account key and the certificate's private key, so it
# is as sensitive as the certificate itself. setup.sh (ENVIRONMENTS=1) lets the
# certificate job's service account, and no other of the from-nothing
# identities, read and write it: each environment's lets-encrypt/ folder only.
#
# The Google Cloud port of eksmanager-bootstrap's terraform/lets-encrypt: the
# same certificate, the same secret shape, the same renewal rule.
# -----------------------------------------------------------------------------

terraform {
  required_version = ">= 1.11.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
    acme = {
      source  = "vancluever/acme"
      version = "~> 2.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  # bucket and prefix supplied by the workflow via -backend-config.
  backend "gcs" {}
}

# The shared services project: where the certificate secrets live.
provider "google" {
  project = var.secrets_project
}

# Let's Encrypt endpoint. Staging issues from an untrusted root and has vastly
# higher rate limits -- the duplicate-certificate limit is 5 per week for an
# identical SAN set, which a rebuild loop reaches in an afternoon. Use staging
# for anything that recreates clusters on the same zone.
provider "acme" {
  server_url = var.acme_use_staging ? "https://acme-staging-v02.api.letsencrypt.org/directory" : "https://acme-v02.api.letsencrypt.org/directory"
}
