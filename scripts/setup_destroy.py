# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""What scripts/setup-destroy.sh (setup.sh --destroy) has to decide, and the
settings' removal.

    count                     a Terraform state on stdin: how many resources
                              it holds (-1 when it cannot be read)
    in-use                    lines "<object name><TAB><count>" on stdin: the
                              states that still hold something, each with how
                              to remove it. Exit 3 when one of them stops the
                              teardown
    delete-settings --project the settings' parameter and its versions

Standard library only.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings  # noqa: E402

BLOCKED = 3


def state_resources(text):
    """How many resources a Terraform state holds; -1 when it cannot be read:
    never taken for empty."""
    try:
        return len(json.loads(text).get("resources") or [])
    except (TypeError, ValueError, AttributeError):
        return -1


def what_a_state_is(name):
    """(what it is and how it is removed, does it stop the teardown) for a
    state's object name in the bucket: <prefix>/default.tfstate."""
    parts = name.split("/")
    if parts[0] == "shared-services":
        return "shared services: bash scripts/shared-services.sh destroy --confirm shared-services", True
    if parts[0] == "environments" and len(parts) >= 3:
        if parts[2] == "lets-encrypt":
            # No destroy exists for a certificate, and none is needed: the
            # state holds the certificate and its key, and nothing that is
            # charged for. Its secret is in Secret Manager.
            return (f"the certificate of environment {parts[1]}: nothing to destroy. The state goes with the "
                    "bucket; the certificate's secret is one of the secrets"), False
        return (f"environment {parts[1]}: the workflow environment-{parts[2]} with action destroy "
                f"(environment {parts[1]})"), True
    if "clusters" in parts and parts.index("clusters") + 1 < len(parts):
        cluster = parts[parts.index("clusters") + 1]
        return f"cluster {cluster}: the workflow bootstrap-destroy-cluster", True
    return "made with this setup: destroy it with what made it", True


def in_use(lines):
    """[(name, count, what, blocks)] for the states that hold something."""
    out = []
    for line in lines:
        line = line.rstrip("\r\n")
        if not line.strip():
            continue
        name, _, count = line.partition("\t")
        try:
            count = int(count)
        except ValueError:
            count = -1
        if count == 0:
            continue
        what, blocks = what_a_state_is(name)
        out.append((name, count, what, blocks))
    return out


def report(found):
    lines = []
    for name, count, what, blocks in found:
        held = "unreadable" if count < 0 else f"{count} resource(s)"
        lines.append(f"  {name}  ({held}){'' if blocks else '  -- does not stop this'}")
        lines.append(f"      {what}")
    return "\n".join(lines)


def delete_settings(project):
    """The settings' parameter: its versions first, Parameter Manager refuses
    to delete a parameter that still has one. True when it was there."""
    described = settings.gcloud("parametermanager", "parameters", "describe", settings.PARAMETER,
                                f"--location={settings.LOCATION}", f"--project={project}", check=False)
    if described.returncode != 0:
        return False
    listed = settings.gcloud("parametermanager", "parameters", "versions", "list",
                             f"--parameter={settings.PARAMETER}", f"--location={settings.LOCATION}",
                             f"--project={project}", "--format=value(name)", check=False)
    for name in (listed.stdout or "").split():
        r = settings.gcloud("parametermanager", "parameters", "versions", "delete", name.rsplit("/", 1)[-1],
                            f"--parameter={settings.PARAMETER}", f"--location={settings.LOCATION}",
                            f"--project={project}", "--quiet", check=False)
        if r.returncode != 0:
            settings.fail(f"Could not delete a version of {settings.PARAMETER} in {project}: {(r.stderr or '').strip()}")
    r = settings.gcloud("parametermanager", "parameters", "delete", settings.PARAMETER,
                        f"--location={settings.LOCATION}", f"--project={project}", "--quiet", check=False)
    if r.returncode != 0:
        settings.fail(f"Could not delete {settings.PARAMETER} in {project}: {(r.stderr or '').strip()}")
    return True


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("count")
    sub.add_parser("in-use")
    s = sub.add_parser("delete-settings")
    s.add_argument("--project", required=True)
    a = p.parse_args(argv)
    if a.cmd == "count":
        print(state_resources(sys.stdin.read()))
        return 0
    if a.cmd == "in-use":
        found = in_use(sys.stdin)
        if found:
            print(report(found))
        return BLOCKED if any(blocks for _, _, _, blocks in found) else 0
    if a.cmd == "delete-settings":
        there = delete_settings(a.project)
        print(f"settings ({settings.PARAMETER}): {'deleted' if there else 'not there'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
