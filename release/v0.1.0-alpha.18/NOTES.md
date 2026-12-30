<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.17

- `scripts/shared-services.sh destroy` no longer leaves a red error on the
  run while Cloud Run holds the subnet. It already removed everything else,
  said `NOT FINISHED` and ended without an error, but the Terraform step
  inside still printed `::error::shared-services: apply failed`, which
  GitHub shows as an error on the run. That line is now an error only when
  the destroy really failed.

Use it with core-stack `v0.1.0-alpha.18`.

## Upgrading from v0.1.0-alpha.17

Nothing is needed.

## Not yet proven

This has not run in Google Cloud: the first destroy with it is yours.

## Thanks

To @lokesh190460-a11y, whose alpha.17 run on GKE found it.
