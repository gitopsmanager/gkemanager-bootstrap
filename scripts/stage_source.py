#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""Copy parts of this repo into a clean folder, to hand to Cloud Build or to
upload for the certificate job.

    stage_source.py <destination> <path> [<path>...]

Each path (a file or a folder, relative to the current directory) keeps its
place under the destination. Left out: Terraform's local working files, build
output, Python's caches. Text files are written with LF line endings whatever
the checkout has, as they run on Linux. A path that does not exist is skipped.
"""
import os
import sys

SKIP_DIRS = {".terraform", "__pycache__", "build", ".git"}
SKIP_FILES = {"tfplan", ".terraform.lock.hcl", "create.auto.tfvars.json", "lets-encrypt.auto.tfvars.json"}
SKIP_ENDS = (".tfstate", ".pyc")
TEXT_ENDS = (".sh", ".py", ".tf", ".json", ".yaml", ".yml", ".md", ".txt", ".tpl", ".hcl")


def wanted(name):
    return name not in SKIP_FILES and not name.endswith(SKIP_ENDS) and ".tfstate." not in name


def copy_file(src, dst):
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(src, "rb") as f:
        data = f.read()
    if src.endswith(TEXT_ENDS):
        data = data.replace(b"\r\n", b"\n")
    with open(dst, "wb") as f:
        f.write(data)


def stage(dest, paths):
    count = 0
    for path in paths:
        path = path.rstrip("/\\")
        if os.path.isfile(path):
            if wanted(os.path.basename(path)):
                copy_file(path, os.path.join(dest, path))
                count += 1
            continue
        for root, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                if wanted(name):
                    src = os.path.join(root, name)
                    copy_file(src, os.path.join(dest, src))
                    count += 1
    return count


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(f"{stage(sys.argv[1], sys.argv[2:])} files staged in {sys.argv[1]}")
