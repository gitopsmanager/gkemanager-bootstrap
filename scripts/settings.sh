#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# The bootstrap's settings, in Google Cloud's Parameter Manager (one
# parameter, gom-bootstrap-settings, in the shared services project).
# setup.sh writes them; the workflows read them on the runner. See
# scripts/settings.py for what each one is.
#
#   bash scripts/settings.sh show  --project <shared services project>
#   bash scripts/settings.sh write --project <shared services project> --set CD_REPO=acme/continuous-deployment
#   bash scripts/settings.sh read  --project <shared services project>
#
# What you need: Python 3.11 or newer and the gcloud command line (signed in).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/find-python.sh
source "$here/find-python.sh"
find_python || { echo "error: $PYTHON_PROBLEM" >&2; exit 1; }

exec python3 "$here/settings.py" "$@"
