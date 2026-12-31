<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.19

- **The handover runs again.** `bootstrap-handover.yml` failed in its first
  step (`attribute "core_stack_dir" is required`): the workflow did not pass
  a setting the node pools stage asks for. Fixed by @lokesh190460-a11y (#6).
- **The `general` pool must have at least 4 CPUs.** A cluster file whose
  `general` pool is smaller (`e2-standard-2`, `e2-medium`) is now refused,
  because the core stack does not fit. The bootstrap node is made the size
  of `general`: on 2 CPUs, Argo CD, Config Connector and External Secrets
  fill it before Traefik's pod arrives, so Traefik never becomes ready; and
  after the handover a single 2-CPU node cannot hold the stack at all.
  `e2-standard-8` is recommended and is what a generated file has.
  `e2-standard-4` is the least, and fits the stack without Headlamp and ECK
  with little to spare. One `e2-standard-4` costs what two `e2-standard-2`
  cost. A machine type whose name does not give its CPUs is not refused.
- **Let's Encrypt: a failed renewal no longer removes the certificate.**
  Renewing replaces the secret's version, and the old version was destroyed
  before Let's Encrypt had been asked for the new certificate. An error
  from Let's Encrypt then left the secret with no version, and the zone's
  clusters without a certificate, until a later run passed. The new version
  is now made first, and the old one is removed after it.
- **Let's Encrypt: the delegation of the public zone is checked again.** The
  check needed `dig`, which the runner image does not have, so every run
  said `dig is not in this image` and went on without it. It now asks a
  public resolver over HTTPS. A zone that is not delegated yet is reported
  at once, with the name servers to add, where before the run failed
  minutes later without saying why.
- **README: the public zone is for Let's Encrypt only.** The stack file's
  `dns_zone_type` stays `private` when you use Let's Encrypt; core-stack
  `v0.1.0-alpha.20` refuses `public` on Google Cloud.

Use it with core-stack `v0.1.0-alpha.20`.

## Upgrading from v0.1.0-alpha.19

- A cluster file with a `general` pool under 4 CPUs is refused by the next
  create or cluster-file run. Change its `machine_type`.
- Nothing to run again: `setup.sh` is unchanged.

## Not yet proven

None of this has run in Google Cloud, apart from the handover fix, which
ran in the alpha.19 test.

- The renewal order: that the new version is made before the old one goes.
- The delegation check from inside the Cloud Run job.
- That 4 CPUs is enough. The alpha.19 run fitted the stack on two
  `e2-standard-2` nodes with Headlamp and ECK off; one `e2-standard-4` has
  not been tried.

## Thanks

To @lokesh190460-a11y, whose alpha.19 run on GKE found all of these and
fixed the handover himself.
