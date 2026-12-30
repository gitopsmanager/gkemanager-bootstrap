<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.18

- Node pools from the CD repo (`install_node_pool_operator`) could not be
  made. Config Connector created the pool and was then refused when it read
  the pool back (`403: Required 'compute.instanceGroupManagers.get'
  permission`), so the pool never became Ready and **install / nodepools**
  did not finish. `setup.sh` now gives the custom role `gomCnrmNodePools`
  that permission.
- `setup.sh` now adds a permission that one of its custom roles lacks. It
  used to leave a role that was already there exactly as it was, so a new
  release's permission never reached a project set up before. It only adds:
  nothing is taken from a role, so what you added yourself stays.

Use it with core-stack `v0.1.0-alpha.19`.

## Upgrading from v0.1.0-alpha.18

Run `setup.sh` again, with the same settings as before. It says
`role gomCnrmNodePools exists in <project>: added compute.instanceGroupManagers.get`.

If a pool was left half made by the failure (the ContainerNodePool says
`UpdateFailed` with `already exists`), delete that pool in Google Cloud after
the role has the permission: Config Connector then makes it again.

A setup from nothing needs nothing more.

## Not yet proven

This has not run in Google Cloud. The permission is the one the error asked
for, and adding it by hand is what let the pool be made in the alpha.18 run.

## Thanks

To @lokesh190460-a11y, whose alpha.18 run on GKE, in a new project, found
the missing permission and worked out the fix.
