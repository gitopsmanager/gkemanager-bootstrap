#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# Create the GitHub Apps the bootstrap needs, and store them in Google Secret
# Manager in your shared services project. This is the script to run; it
# finds a working Python and hands everything on to create_apps.py.
#
#   bash scripts/create-apps.sh --org acme --project acme-shared
#   bash scripts/create-apps.sh --org acme --project acme-shared \
#        --cd-repo acme/continuous-deployment
#   bash scripts/create-apps.sh --org acme --project acme-shared \
#        --cd-repo acme/continuous-deployment \
#        --record-repo acme/gkemanager-bootstrap --record-repo acme/core-stack
#   bash scripts/create-apps.sh --help
#
# What you need: Python 3.11 or newer, the gcloud command line (signed in),
# and openssl (it ships with Git for Windows).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/find-python.sh
source "$here/find-python.sh"
find_python || { echo "error: $PYTHON_PROBLEM" >&2; exit 1; }

exec python3 "$here/create_apps.py" "$@"
