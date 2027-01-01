<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.20

- **Running the create again after the handover no longer makes the
  bootstrap pool again.** The handover removes the bootstrap pool, but
  `bootstrap-create-cluster.yml` never said the pool should stay gone, so a
  later run of it planned `1 to add` and made the pool again. A new step,
  "Handed over already?", looks at the live cluster before the node pools
  stage: when the cluster has pools and none of them is `bootstrap`, the
  bootstrap pool is not made. A create that failed before it made any pool
  gets its bootstrap pool as before. Fixed by @lokesh190460-a11y (#7).
- **Let's Encrypt: a SERVFAIL answer stops the run.** The delegation check
  treated SERVFAIL from the public resolver like not reaching the resolver
  at all: it warned and went on, and Let's Encrypt then failed later
  without saying why. SERVFAIL means the name cannot be resolved, often
  because its DNSSEC is broken. The run now stops there and says so. Not
  reaching the resolver is still only a warning. Fixed by
  @lokesh190460-a11y (#8).
- **`setup.sh --destroy` removes what `setup.sh` made.** The runner, shared
  services and Let's Encrypt service accounts with every role they hold,
  the custom roles, the settings, the image repository when it is the one
  `setup.sh` made, and, last, the state bucket with everything in it. It
  refuses while any Terraform state still holds a cluster, an environment
  or shared services, and names what to run for each. It asks for the
  shared services project's id before it changes anything (or
  `--confirm <project id>`). Secrets, the GitHub Apps' keys among them, are
  kept unless `--delete-secrets` is given. See "Removing what `setup.sh`
  made" in the README.
- **README: one runner, broad rights.** Said plainly in "The identities":
  every workflow on the runner acts as `gom-runner`, the destroy included.
  Right for trying the stack in projects of its own; GitOps Manager's
  subscription is the restricted design.
- **The handover README is up to date.** It no longer says the handover is
  untested, and says a pool's `count` is written as `Count`.

Use it with core-stack `v0.1.0-alpha.21`.

## Upgrading from v0.1.0-alpha.20

Nothing to run again. `setup.sh` without `--destroy` does what it did.

## Proven by the v0.1.0-alpha.20 run

The three points alpha.20 listed as not yet proven all passed on GKE:

- The renewal order: the new secret version was made four seconds before
  the old one was removed.
- The delegation check from inside the job: it refused a zone that was not
  delegated yet and printed the name servers to add.
- One `e2-standard-4` node holds the stack without Headlamp and ECK: 76% of
  its CPU and 51% of its memory requested, nothing Pending. It fits, with
  little room left.

## Not yet proven

- Both fixes above were checked with a stand-in for `gcloud`, not on a live
  cluster. The SERVFAIL path needs a broken delegation to see, and the
  stand-in is the test we intend for it.
- `setup.sh --destroy` has not run in Google Cloud.

## Known

- One `environment-dns` run with action destroy failed in the alpha.20
  test. The cause is not known yet. The workflow refuses, on purpose, while
  a zone still holds a record other than its own NS and SOA or a cluster
  file still names the zone; whether that is what happened is being
  checked.

## Thanks

To @lokesh190460-a11y, for both fixes and for the alpha.20 run that found
them: a wider round than we asked for, with reruns of every workflow,
day-2 changes, deleted pods and nodes, and a destroy checked for
leftovers.
