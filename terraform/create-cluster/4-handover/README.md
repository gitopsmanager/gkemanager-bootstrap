<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
# 4-handover

**Built, not yet tested** (GKE is on hold). There is no Terraform module here:
the handover is a request the GitOps Manager GUI runs (Node pools, "Hand over
from the create"), whose last step is this repo's
[`bootstrap-handover.yml`](../../../.github/workflows/bootstrap-handover.yml).

The create makes the cluster with one small pool, `bootstrap` (`2-nodepools`),
so the platform has somewhere to run. The cluster file's own pools are made by
Config Connector, from the CD repo, like every later change to them. The
handover moves the cluster from the one to the other, once the core stack has
installed Config Connector (`install_node_pool_operator` on in
`stacks/<cluster>.json`; core-stack `components/config-connector`), whose
identity the create has made (`terraform/cluster-identities/cnrm`).

1. **Config Connector on.** `install_node_pool_operator` set in the stack file,
   and the `config-connector` component installed.
2. **The pools, rendered and waited on.** The cluster file's `node_pools`
   become core-stack `components/nodepools/values.<cluster>.yaml` entries:
   `general` and the rest as they are, a pool named `system` with
   `System: true` (tainted `CriticalAddonsOnly`), `count` as `Min` and `Max`
   (per zone), `disk_size` as `DiskSize`, `spot` as `Spot`. The nodepools task
   renders them into `<cluster>/nodepools/render/` in the CD repo as
   ContainerNodePools, syncs them, and waits until every pool is RUNNING at its
   file's settings (`components/nodepools/verify.py --cloud gcp`).
3. **The node service account handed to Config Connector** (`cd-files.yml`
   `adopt-cluster-identities`, core-stack `tools/cd_adopt.py`). Its project
   roles stay Terraform's: they are not on Config Connector's fixed list.
4. **The bootstrap pool removed** (`bootstrap-handover.yml`). It refuses unless
   every pool but `bootstrap` is RUNNING, then runs `2-nodepools` again with
   `runtime.bootstrap_pool` false: Terraform deletes the pool, GKE drains its
   node, and its pods move to the new pools (both carry `sku=general`). The
   state then holds no pool, and later re-runs of the create change nothing.
   Safe to run again.

Never the other way round: the bootstrap pool goes only after the new pools
are Ready, so the cluster always has a pool. One way: once handed over, the
pools and the adopted identity belong to the CD repo, not Terraform.

On AWS and Azure the GUI starts the core stack and then this handover by
itself after a create; on GKE, while it is on hold, both are started by hand.
A handover that stays failed or running for over an hour raises the
`handover-stuck` ops alert.
