<!-- Copyright (c) 2026 GitOps Manager, S.L. SPDX-License-Identifier: Apache-2.0 -->
# Release notes

Every tag of this repo has its notes here, in `release/<tag>/NOTES.md`, and
the same text on the tag's page under
[Releases](https://github.com/gitopsmanager/gkemanager-bootstrap/releases).

Each file says what changed since the tag before it, what to do when moving
from that tag, and who to thank. A tag of this repo and the tag of
[core-stack](https://github.com/gitopsmanager/core-stack) with the same
number are tested together: use the two together.

## Making a release

1. Write `release/<tag>/NOTES.md`, and commit it with the changes it
   describes.
2. Tag that commit and push the tag.
3. Put the notes on the tag's page:

   ```bash
   gh release create <tag> --prerelease --notes-file release/<tag>/NOTES.md
   ```

   Leave `--prerelease` out once GKE Manager's bootstrap is past alpha and beta.
