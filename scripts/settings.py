#!/usr/bin/env python3
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""The bootstrap's settings, kept in Google Cloud's Parameter Manager.

One parameter, gom-bootstrap-settings, in the shared services project: a JSON
object of names and values (the state bucket, the CD repo, the core-stack
release, ...). setup.sh writes it; the workflows read it on the runner, as the
runner's own identity. Nothing of it is a GitHub variable or secret.

    settings.py read  --project P [--overrides JSON] [--github-env FILE] [--require A,B]
    settings.py write --project P --set NAME=VALUE [--set ...]
    settings.py show  --project P

read prints the settings as NAME=VALUE lines, or appends them to --github-env
(the file $GITHUB_ENV names) for the steps that follow. --overrides is a JSON
object of values for this one run: a name set there wins over the stored one
(scripts/shared-services.sh passes the settings found in its environment).

write keeps what is stored and changes only the names given; an empty value
leaves the stored one as it is. Each change is a new version of the parameter
(older ones stay), and nothing is written when nothing changes.

Parameter Manager holds settings, not secrets: the GitHub Apps' keys and the
passwords stay in Secret Manager.
"""
import argparse
import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile

PARAMETER = "gom-bootstrap-settings"
LOCATION = "global"

# Every setting, and what it is.
KEYS = {
    "CREATE_CLUSTER_STATE_BUCKET": "the GCS bucket for every state",
    "SECRETS_PROJECT": "the shared services project (Secret Manager)",
    "DNS_PROJECT": "the Cloud DNS zones' project, when a cluster file names none (default: SECRETS_PROJECT)",
    "NETWORK_PROJECT": "the one network's project",
    "REGION": "the shared services region",
    "CD_REPO": "owner/name of the CD repo",
    "CORE_STACK_REF": "the core-stack tag or commit",
    "CORE_STACK_REPO": "owner/name of the core-stack repo (default gitopsmanager/core-stack)",
    "RUNNER_IMAGE": "the runner image in Artifact Registry, by digest",
    "RUNNER_SERVICE_ACCOUNT": "the service account the runner runs as",
    "SHARED_SERVICES_SERVICE_ACCOUNT": "the service account shared services are made as (Cloud Build)",
    "LETS_ENCRYPT_SERVICE_ACCOUNT": "the service account the certificate job runs as",
    "LETS_ENCRYPT_EMAIL": "Let's Encrypt's registration contact",
    "COST_LABEL_NAME": "a cost label's name, on everything made",
    "COST_LABEL_VALUE": "its value",
}
DEFAULTS = {"CORE_STACK_REPO": "gitopsmanager/core-stack"}


def fail(message):
    print(f"::error::{message}", file=sys.stderr)
    sys.exit(1)


def gcloud(*args, check=True):
    # On Windows this finds gcloud.cmd; it is run by its full path.
    exe = shutil.which("gcloud")
    if not exe:
        fail("gcloud (the Google Cloud command line) is not on the PATH")
    return subprocess.run([exe, *args], capture_output=True, text=True, check=check)


def merge(stored, overrides):
    """The stored settings with the overrides laid over them. Only known
    names, and only values that are set; then the defaults and STATE_BUCKET,
    the name the workflows' steps use."""
    out = {k: str(v) for k, v in (stored or {}).items() if k in KEYS and v not in (None, "")}
    for k, v in (overrides or {}).items():
        if k in KEYS and v not in (None, ""):
            out[k] = str(v)
    for k, v in DEFAULTS.items():
        out.setdefault(k, v)
    if "SECRETS_PROJECT" in out:
        out.setdefault("DNS_PROJECT", out["SECRETS_PROJECT"])
    if "CREATE_CLUSTER_STATE_BUCKET" in out:
        out["STATE_BUCKET"] = out["CREATE_CLUSTER_STATE_BUCKET"]
    return out


def changed(stored, updates):
    """What a write stores: the stored settings with the non-empty updates.
    None when that changes nothing."""
    unknown = sorted(k for k in updates if k not in KEYS)
    if unknown:
        raise ValueError(f"not a setting: {', '.join(unknown)} (known: {', '.join(sorted(KEYS))})")
    new = dict(stored or {})
    for k, v in updates.items():
        if v != "":
            new[k] = v
    return None if new == (stored or {}) else new


def env_lines(settings):
    lines = []
    for k in sorted(settings):
        v = settings[k]
        if "\n" in v or "\r" in v:
            raise ValueError(f"the setting {k} holds a line break")
        lines.append(f"{k}={v}")
    return lines


def newest_version(project):
    """The id of the parameter's newest version, or None when the parameter
    has none (or does not exist, or cannot be read: the reason is returned)."""
    r = gcloud("parametermanager", "parameters", "versions", "list", f"--parameter={PARAMETER}",
               f"--location={LOCATION}", f"--project={project}", "--sort-by=~createTime", "--limit=1",
               "--format=value(name)", check=False)
    if r.returncode != 0:
        return None, (r.stderr or "").strip().splitlines()[-1:] or ["gcloud failed"]
    name = r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
    return (name.rsplit("/", 1)[-1] or None), None


def load(project):
    """(settings, why not): the stored settings, {} when there are none."""
    version, why = newest_version(project)
    if not version:
        return {}, (why[0] if why else None)
    r = gcloud("parametermanager", "parameters", "versions", "describe", version, f"--parameter={PARAMETER}",
               f"--location={LOCATION}", f"--project={project}", "--format=value(payload.data)", check=False)
    if r.returncode != 0:
        return {}, (r.stderr or "").strip().splitlines()[-1] if r.stderr.strip() else "gcloud failed"
    try:
        doc = json.loads(base64.b64decode(r.stdout.strip()).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}, f"version {version} of {PARAMETER} is not JSON"
    if not isinstance(doc, dict):
        return {}, f"version {version} of {PARAMETER} is not a JSON object"
    return doc, None


def cmd_read(a):
    try:
        overrides = json.loads(a.overrides) if a.overrides else {}
    except ValueError:
        fail("--overrides is not JSON")
    if not isinstance(overrides, dict):
        overrides = {}
    # Where: the project given, else the one an override names, else the one
    # the runner says its secrets are in.
    a.project = (a.project or str(overrides.get("SECRETS_PROJECT") or "")
                 or os.environ.get("GOM_SECRETS_PROJECT", ""))
    stored, why = ({}, "no project given") if not a.project else load(a.project)
    settings = merge(stored, overrides)
    missing = [k for k in dict.fromkeys(a.require.split(",") if a.require else []) if k and not settings.get(k)]
    if missing:
        where = f"the parameter {PARAMETER} in {a.project}" if a.project else "Parameter Manager (the runner names no project: GOM_SECRETS_PROJECT)"
        fail(f"No value for {', '.join(missing)}. The settings are read from {where}"
             f"{' (' + why + ')' if why else ''}: run setup.sh, which writes them, or "
             f"bash scripts/settings.sh write --project <project> --set NAME=VALUE.")
    lines = env_lines(settings)
    if a.github_env:
        with open(a.github_env, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        source = f"{PARAMETER} in {a.project}" if stored else "nothing stored"
        print(f"Settings ({source}): {', '.join(sorted(settings))}")
    else:
        print("\n".join(lines))


def cmd_show(a):
    stored, why = load(a.project)
    if not stored:
        print(f"No settings in {PARAMETER} in {a.project}{': ' + why if why else ''}")
        return
    for k in sorted(stored):
        print(f"  {k:34} {stored[k]}")


def cmd_write(a):
    updates = {}
    for item in a.set or []:
        if "=" not in item:
            fail(f"--set takes NAME=VALUE, not {item}")
        k, v = item.split("=", 1)
        updates[k] = v
    described = gcloud("parametermanager", "parameters", "describe", PARAMETER, f"--location={LOCATION}",
                       f"--project={a.project}", "--format=value(name)", check=False)
    if described.returncode != 0:
        made = gcloud("parametermanager", "parameters", "create", PARAMETER, f"--location={LOCATION}",
                      f"--project={a.project}", "--parameter-format=JSON", check=False)
        if made.returncode != 0:
            fail(f"Could not make the parameter {PARAMETER} in {a.project}: {(made.stderr or '').strip()}")
        print(f"parameter {PARAMETER} made in {a.project}")
        stored = {}
    else:
        stored, why = load(a.project)
        if why and not stored:
            # A parameter with no version yet is fine; anything else is not.
            version, _ = newest_version(a.project)
            if version:
                fail(f"Could not read {PARAMETER} in {a.project}: {why}")
    try:
        new = changed(stored, updates)
    except ValueError as e:
        fail(str(e))
    if new is None:
        print(f"settings in {PARAMETER}: nothing to change")
        return
    version = "v" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dt%H%M%S")
    # From a file: JSON does not survive every shell's command line.
    with tempfile.TemporaryDirectory() as work:
        payload = os.path.join(work, "settings.json")
        with open(payload, "w", encoding="utf-8", newline="\n") as f:
            json.dump(new, f, indent=2, sort_keys=True)
        r = gcloud("parametermanager", "parameters", "versions", "create", version, f"--parameter={PARAMETER}",
                   f"--location={LOCATION}", f"--project={a.project}",
                   f"--payload-data-from-file={payload}", check=False)
    if r.returncode != 0:
        fail(f"Could not write version {version} of {PARAMETER} in {a.project}: {(r.stderr or '').strip()}")
    names = sorted(k for k in new if new[k] != (stored or {}).get(k))
    print(f"settings in {PARAMETER}: version {version} ({', '.join(names)})")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("read")
    s.add_argument("--project", default="")
    s.add_argument("--overrides", default="")
    s.add_argument("--github-env", default="")
    s.add_argument("--require", default="")
    s.set_defaults(fn=cmd_read)
    s = sub.add_parser("write")
    s.add_argument("--project", required=True)
    s.add_argument("--set", action="append")
    s.set_defaults(fn=cmd_write)
    s = sub.add_parser("show")
    s.add_argument("--project", required=True)
    s.set_defaults(fn=cmd_show)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
