<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.21

- **The create's refusal of a shared-core machine type says why.** A
  cluster file with `e2-micro`, `e2-small` or `e2-medium` was refused with
  "has 2 CPUs", which reads as if 2 were enough. Those types show 2 CPUs
  but are given only part of them. The message now says so: "is a
  shared-core type, given only part of 2 CPUs". `f1-micro` and
  `g1-small` are counted as the 1 CPU they have. Reported by
  @lokesh190460-a11y.
- **A custom machine type written the older way is checked.**
  `custom-2-4096`, with no family in front, was not recognised, so the
  create let it through without checking its CPUs. It is now read like
  `n2-custom-2-4096`, and refused for the `general` pool when it has fewer
  than 4. Reported by @lokesh190460-a11y.

Use it with core-stack `v0.1.0-alpha.22`.

## Upgrading from v0.1.0-alpha.21

Nothing to run again. Only the create's check of the cluster file changed.
One file that passed before is refused now: a `general` pool on an
older-form custom type with fewer than 4 CPUs, such as `custom-2-4096`.

## Not yet proven

Carried over from alpha.21, until the alpha.21 run reports back:

- The create-again fix and the SERVFAIL stop were checked with a stand-in
  for `gcloud`, not on a live cluster.
- `setup.sh --destroy` has not run in Google Cloud.

## Known

- One `environment-dns` run with action destroy failed in the alpha.20
  test. The cause is still not known: it needs that run's log. The
  workflow refuses, on purpose, while a zone still holds a record other
  than its own NS and SOA or a cluster file still names the zone.
