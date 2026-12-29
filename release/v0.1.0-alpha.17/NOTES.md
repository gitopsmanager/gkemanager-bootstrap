<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
## What changed since v0.1.0-alpha.13

There is no alpha.14, 15 or 16 of this repo: the number follows core-stack,
and this release goes with core-stack `v0.1.0-alpha.17`.

- **A cluster's External Secrets no longer reads every secret in the shared
  services project.** Its grant now carries a condition: the secrets whose
  names start with `gkemanager-`, and its own zone's certificate. It cannot
  read the bootstrap's own GitHub App keys (`gom-runner-github-app`,
  `gom-record-github-app`), another zone's certificate, or anything else
  kept in that project.
- **For that, the secrets the core stack reads have new names**, with the
  product's name in front as `/EKSManager/` and `/EKSManagerZones/` are on
  AWS:

  | Before | Now |
  |---|---|
  | `global-cd-repo-secret` | `gkemanager-global-cd-repo-secret` |
  | `global-arc-global-arc-runner-<org>` | `gkemanager-global-arc-global-arc-runner-<org>` |
  | `<cluster>-argocd-admin-secret` | `gkemanager-<cluster>-argocd-admin-secret` |
  | `global-headlamp-oidc` | `gkemanager-global-headlamp-oidc` |
  | `<zone_prefix>-dns-zone-certs` | `gkemanagerzones-<zone_prefix>-dns-zone-certs` |

  `gom-runner-github-app` and `gom-record-github-app` keep their names.
  The README has a new section, "Secret names".
- A secret of your own that an ExternalSecret should read from that project
  is now named `gkemanager-<name>` too.

## Upgrading from v0.1.0-alpha.13

Use it with core-stack `v0.1.0-alpha.17` or later: an older core-stack
looks for the old names.

The simplest way is a setup from nothing. On a project set up before, the
secrets are still under their old names, and nothing renames them. Copy
each one in the shared services project, then run the cluster's create
again so that `3-platform` puts the condition on the grant:

```bash
copy() { gcloud secrets versions access latest --secret "$1" --project "$P" \
  | gcloud secrets create "$2" --project "$P" --data-file=- ; }
P=<shared services project>
copy global-cd-repo-secret              gkemanager-global-cd-repo-secret
copy global-arc-global-arc-runner-<org> gkemanager-global-arc-global-arc-runner-<org>
copy <zone_prefix>-dns-zone-certs       gkemanagerzones-<zone_prefix>-dns-zone-certs
```

The Argo CD admin password is made anew under its new name by the create;
a certificate from the Let's Encrypt job is issued anew under its new name
at the job's next run.

## Not yet proven

None of this has run in Google Cloud. The condition's form is the one
Google documents for Secret Manager, and this repo already uses one like it
for the certificate job, but the first real run is yours. If External
Secrets is refused its secrets, the install stops at its first component,
`external-secrets`, or at `argo-cd` straight after.

## Thanks

To @lokesh190460-a11y, who pointed out that External Secrets could read the
GitHub App keys.
