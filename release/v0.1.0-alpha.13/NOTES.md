<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.12

- `setup.sh` now works on a project that was used before. A custom role
  that was deleted is kept by Google Cloud for 7 days, and `setup.sh` took
  it for a working role and then failed with "Cannot add new grants to
  deleted role". It now restores such a role, with this release's
  permissions.
- The README and the shared services schema say what skipping Let's Encrypt
  means: each environment's certificate is then yours to store, as
  `<zone_prefix>-dns-zone-certs`, before the core stack is installed. From
  core-stack `v0.1.0-alpha.13` the install looks for it first and stops,
  before installing anything, when it is not there.
- `scripts/shared-services.sh destroy` no longer fails at the subnet. Cloud
  Run keeps the runner's addresses in the subnet for one to two hours after
  the runner is gone, and they cannot be released by hand. The destroy now
  removes everything else, says `NOT FINISHED` and what is left (the subnet
  and the network, which cost nothing), and ends without an error. Run it
  again a few hours later and it removes the rest.
- Release notes: every tag now has its notes in `release/<tag>/NOTES.md`
  and on its page under Releases.

Use it with core-stack `v0.1.0-alpha.13`.

## Upgrading from v0.1.0-alpha.12

Nothing is needed.

## Thanks

To @lokesh190460-a11y, whose second run from nothing found all three.
