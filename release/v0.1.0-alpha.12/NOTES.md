<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.10

There is no v0.1.0-alpha.11 of this repo: core-stack's alpha.11 changed
nothing here.

- `scripts/create-apps.sh` stores the runner App a second time, as
  `global-arc-global-arc-runner-<org>`, where core-stack's runner sets read
  the App they register with. With `install_arc` on in the stack file (the
  default), a from-nothing install then gets the GitHub Actions runner
  controller and one working deploy runner set. Before, the install stopped
  at the runner set, before the example app.
- `--arc-secret-only` makes that copy from a runner App that is already
  stored: no new App, and no browser.
- The build runner set, which builds container images on the cluster, is a
  paid feature of GitOps Manager and is not installed.

Use it with core-stack `v0.1.0-alpha.12`.

## Upgrading from v0.1.0-alpha.10

With Apps made by alpha.10 or before, run once:

```bash
bash scripts/create-apps.sh --org <your-org> --project <shared services project> --arc-secret-only
```

## Thanks

To @lokesh190460-a11y, whose run of alpha.10 on GKE from nothing found that
the runner set could not install.
