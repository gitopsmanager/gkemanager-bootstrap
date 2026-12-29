# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
"""Create the GitHub Apps the bootstrap needs, and store them.

Run it through the wrapper beside it, which finds a working Python:

  bash scripts/create-apps.sh --org acme --project acme-shared

It makes up to three private GitHub Apps under your GitHub organization and
stores each one in Google Secret Manager, in your shared services project.

  The runner App (always made)
    Lets the bootstrap's runner register itself on your organization.
    Permissions: organization self-hosted runners: write, metadata: read.
    No webhook. Stored as the secret "gom-runner-github-app".
    It is stored a second time as "gkemanager-global-arc-global-arc-runner-<org>" (the
    organization's name in lower case): the name core-stack's runner sets
    read. With install_arc on, the core stack installs the GitHub Actions
    runner controller and one deploy runner set on the cluster, and that
    runner set registers on your organization as this same App, which
    already has the one permission it needs.

  The CD App (only with --cd-repo)
    Lets Argo CD read your CD repo, and the workflows write to it.
    Permissions: contents: write, pull requests: write, metadata: read.
    No webhook. Installed on your CD repo and on no other repo. Stored as
    the secret "gkemanager-global-cd-repo-secret".

  The record App (only with --record-repo)
    Lets this repo's workflows commit what they made (the cluster files and
    the records) to your copy of this repo, and read your private copy of
    core-stack. Permissions: contents: write, pull requests: write,
    metadata: read. No webhook. Installed on the repos you name with
    --record-repo and on no other. Stored as the secret
    "gom-record-github-app", which the workflows read on the runner
    (.github/actions/app-token): nothing of it is set on GitHub.

For each App it first tells you what the two browser steps below will ask
and waits for you to press Enter. Then:

  1. It opens your browser on a GitHub page that asks you to confirm the new
     private App, with its settings filled in.
  2. It opens a second GitHub page where you install the App, and waits
     until GitHub shows the installation.
       - The runner App must be installed on the organization. Which
         repositories you pick does not matter to it, so pick "Only select
         repositories" and choose your copy of this repo.
       - The CD App must be installed on the CD repo and on no other. An
         installation on all repositories, or on any other repo, is not
         accepted: it says what it found and waits for you to change it.
       - The record App must be installed on the repos given with
         --record-repo and on no other, checked the same way.
  3. It stores the App in Secret Manager with the gcloud command line you
     are already signed in to.

It needs no GitHub sign-in and no token: you create and install each App
yourself in the browser, and from then on it talks to GitHub as that App.

The private key is never printed and never written to a file that outlives
the run. It is held in memory, sent to gcloud on standard input, and kept in
one temporary file (readable only by you) while openssl signs with it; that
file is deleted before the script ends.

What you need installed
  - Python 3.11 or newer (standard library only, nothing to pip install)
  - gcloud, signed in, able to manage secrets in the shared services project
  - openssl (it ships with Git for Windows; the script also looks beside git)

Limits
  - A GitHub organization is required. A personal account is refused: the
    runner registers on an organization.
  - The Apps are private, and GitHub only lets a private App be installed on
    the account that owns it. So the CD repo must belong to the organization.
  - You must be an owner of the organization (or one of its GitHub App
    managers) to create an App under it.
  - Corporate networks that inspect HTTPS traffic are not supported.
  - It never replaces a stored secret unless you pass --replace, and it
    checks that before any App is created.

Apps made before the second copy existed
  --arc-secret-only makes no App and opens no browser. It reads the runner
  App you already stored and stores the second copy from it:

    bash scripts/create-apps.sh --org acme --project acme-shared --arc-secret-only
"""

from __future__ import annotations

import argparse
import base64
import html
import http.server
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

API = "https://api.github.com"
USER_AGENT = "gkemanager-bootstrap-create-apps"
RUNNER_SECRET = "gom-runner-github-app"
CD_SECRET = "gkemanager-global-cd-repo-secret"
RECORD_SECRET = "gom-record-github-app"
# The runner App a second time, under the name core-stack's runner sets read
# (components/arc-runner-sets: global-arc-<the Secret's name on the cluster>,
# and that Secret is global-arc-runner-<org>).
ARC_SECRET_PREFIX = "gkemanager-global-arc-global-arc-runner-"
RUNNER_KEYS = ("github_app_id", "github_app_installation_id",
               "github_app_private_key", "github_org_url")
SECRET_LABELS = "managed-by=gkemanager-bootstrap"
HOMEPAGE = "https://github.com/gitopsmanager/gkemanager-bootstrap"
APP_NAME_MAX = 34  # GitHub's limit for an App name
HTTP_TIMEOUT = 30  # seconds, every network call
GCLOUD_TIMEOUT = 120  # seconds, every gcloud call
POLL_SECONDS = 5

# What each App may do. All are private and have no webhook.
RUNNER_PERMISSIONS = {
    "organization_self_hosted_runners": "write",
    "metadata": "read",
}
CD_PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "metadata": "read",
}

# The record App commits through pull requests, as the CD App does.
RECORD_PERMISSIONS = dict(CD_PERMISSIONS)

EXAMPLES = """examples:
  bash scripts/create-apps.sh --org acme --project acme-shared
  bash scripts/create-apps.sh --org acme --project acme-shared --cd-repo acme/continuous-deployment
  bash scripts/create-apps.sh --org acme --project acme-shared --cd-repo acme/continuous-deployment \\
       --record-repo acme/gkemanager-bootstrap --record-repo acme/core-stack
  bash scripts/create-apps.sh --org acme --project acme-shared --replace
  bash scripts/create-apps.sh --org acme --project acme-shared --arc-secret-only

Needs gcloud (signed in) and openssl. A GitHub organization is required.
Corporate networks that inspect HTTPS traffic are not supported.
"""


class Fail(Exception):
    """An error to show the person, without a traceback."""


def say(text: str = "") -> None:
    print(text, flush=True)


# --------------------------------------------------------------------------
# Pure helpers (no network, no programs)
# --------------------------------------------------------------------------

def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64text(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def parse_repo(value: str) -> str:
    """argparse type for org/name."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", value):
        raise argparse.ArgumentTypeError(
            f"'{value}' is not a repo in the form org/name")
    return value


def parse_org(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", value):
        raise argparse.ArgumentTypeError(
            f"'{value}' is not an organization name. Give the name only, "
            "as in --org acme, not a URL")
    return value


def parse_project(value: str) -> str:
    """argparse type for a Google Cloud project id (not its name or number)."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", value):
        raise argparse.ArgumentTypeError(
            f"'{value}' is not a Google Cloud project id. A project id is 6 "
            "to 30 lowercase letters, digits and hyphens, and starts with a "
            "letter, as in acme-shared")
    return value


def default_runner_app_name(org: str) -> str:
    """gom-runner-<org>, cut to the length GitHub allows."""
    return f"gom-runner-{org}"[:APP_NAME_MAX].rstrip("-")


def default_cd_app_name(org: str) -> str:
    """gom-cd-<org>, cut to the length GitHub allows."""
    return f"gom-cd-{org}"[:APP_NAME_MAX].rstrip("-")


def default_record_app_name(org: str) -> str:
    """gom-record-<org>, cut to the length GitHub allows."""
    return f"gom-record-{org}"[:APP_NAME_MAX].rstrip("-")


def arc_secret_name(org: str) -> str:
    """Where core-stack's runner sets look for the organization's App.

    Lower case: the stack file's github_org also names a namespace and a
    Secret on the cluster, which Kubernetes only takes in lower case.
    """
    return ARC_SECRET_PREFIX + org.lower()


def new_app_url(org: str, state: str) -> str:
    query = urllib.parse.urlencode({"state": state})
    return (f"https://github.com/organizations/"
            f"{urllib.parse.quote(org, safe='')}/settings/apps/new?{query}")


def app_settings_url(org: str, slug: str) -> str:
    return f"https://github.com/organizations/{org}/settings/apps/{slug}"


def manifest_template(permissions: dict) -> dict:
    """An App manifest without its name and redirect_url.

    There is deliberately no hook_attributes block: the App has no webhook.
    If GitHub ever refuses a manifest without one, add
    "hook_attributes": {"url": "https://example.com/unused", "active": false}
    here.
    """
    return {
        "url": HOMEPAGE,
        "public": False,
        "default_permissions": dict(permissions),
        "default_events": [],
    }


def runner_manifest_template() -> dict:
    return manifest_template(RUNNER_PERMISSIONS)


def cd_manifest_template() -> dict:
    return manifest_template(CD_PERMISSIONS)


def record_manifest_template() -> dict:
    return manifest_template(RECORD_PERMISSIONS)


def build_manifest(template: dict, name: str, redirect_url: str) -> dict:
    """The template with name and redirect_url filled in."""
    manifest = dict(template)
    manifest["name"] = name
    manifest["redirect_url"] = redirect_url
    return manifest


def build_start_page(manifest: dict, post_url: str) -> str:
    """A page that at once POSTs the manifest to GitHub."""
    manifest_json = json.dumps(manifest, separators=(",", ":"))
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Create the GitHub App</title></head>
<body>
<p>Sending you to GitHub to create the App ...</p>
<form id="f" method="post" action="{html.escape(post_url, quote=True)}">
<input type="hidden" name="manifest" value="{html.escape(manifest_json, quote=True)}">
<noscript><button type="submit">Continue to GitHub</button></noscript>
</form>
<script>document.getElementById("f").submit();</script>
</body>
</html>
"""


def build_message_page(title: str, text: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{html.escape(title)}</title></head>
<body><h3>{html.escape(title)}</h3><p>{html.escape(text)}</p></body>
</html>
"""


def build_jwt(client_id: str, sign, now: int | None = None) -> str:
    """A GitHub App JWT (RS256). sign(bytes) -> signature bytes."""
    now = int(time.time()) if now is None else now
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 60, "exp": now + 540, "iss": client_id}
    signing_input = (
        b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    )
    signature = sign(signing_input.encode("ascii"))
    return signing_input + "." + b64url(signature)


def build_runner_secret(app_id, installation_id, pem: str, org: str) -> dict:
    """What the runner's register script reads from Secret Manager.

    A Secret manifest as JSON: every value under "data" is the base64 of the
    real text.
    """
    return {
        "data": {
            "github_app_id": b64text(str(app_id)),
            "github_app_installation_id": b64text(str(installation_id)),
            "github_app_private_key": b64text(pem),
            "github_org_url": b64text(f"https://github.com/{org}"),
        },
    }


def build_cd_secret(app_id, installation_id, pem: str) -> dict:
    """What the create-cluster Terraform reads for Argo CD's repo secret.

    A Secret manifest as JSON: every value under "data" is the base64 of the
    real text.
    """
    return {
        "data": {
            "githubAppID": b64text(str(app_id)),
            "githubAppInstallationID": b64text(str(installation_id)),
            "githubAppPrivateKey": b64text(pem),
        },
    }


# --------------------------------------------------------------------------
# External programs
# --------------------------------------------------------------------------

def find_openssl() -> str | None:
    """openssl on PATH, or the one that ships beside git."""
    found = shutil.which("openssl")
    if found:
        return found
    git = shutil.which("git")
    if not git:
        return None
    exe = "openssl.exe" if os.name == "nt" else "openssl"
    starts = [Path(git).resolve().parent]
    try:
        out = subprocess.run([git, "--exec-path"], capture_output=True,
                             text=True, timeout=20)
        if out.returncode == 0 and out.stdout.strip():
            starts.append(Path(out.stdout.strip()))
    except (OSError, subprocess.SubprocessError):
        pass
    for start in starts:
        # git sits in <git root>/cmd, <git root>/bin or <git root>/mingw64/bin,
        # so the root is a few folders up.
        for root in [start, *list(start.parents)[:4]]:
            for sub in ("usr/bin", "mingw64/bin"):
                candidate = root / sub / exe
                if candidate.is_file():
                    return str(candidate)
    return None


def find_tools() -> dict:
    tools = {
        # On Windows this finds gcloud.cmd; it is run by its full path.
        "gcloud": shutil.which("gcloud"),
        "openssl": find_openssl(),
    }
    hints = {
        "gcloud": "gcloud (the Google Cloud command line)",
        "openssl": "openssl (ships with Git for Windows; looked on PATH and beside git)",
    }
    missing = [hints[name] for name, path in tools.items() if not path]
    if missing:
        raise Fail("these programs are needed and were not found:\n  - "
                   + "\n  - ".join(missing))
    return tools


def run(cmd: list, stdin: bytes | None = None, timeout: int = 60):
    """Run a program, without a shell. Returns (exit code, stdout, stderr).

    Anything secret goes in `stdin`, never in `cmd`.
    """
    try:
        done = subprocess.run(
            cmd,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise Fail(f"'{Path(cmd[0]).name} {cmd[1]} ...' did not finish in "
                   f"{timeout} seconds") from None
    except OSError as err:
        raise Fail(f"could not run {cmd[0]}: {err}") from None
    return (done.returncode,
            done.stdout.decode("utf-8", "replace").strip(),
            done.stderr.decode("utf-8", "replace").strip())


def must(cmd: list, what: str, stdin: bytes | None = None,
         timeout: int = 60) -> str:
    code, out, err = run(cmd, stdin=stdin, timeout=timeout)
    if code != 0:
        raise Fail(f"{what} failed:\n  {err or out or f'exit code {code}'}")
    return out


# --------------------------------------------------------------------------
# Google Secret Manager, through gcloud
# --------------------------------------------------------------------------

def cmd_auth_list(gcloud: str) -> list:
    return [gcloud, "auth", "list", "--filter=status:ACTIVE",
            "--format=value(account)"]


def cmd_project_describe(gcloud: str, project: str) -> list:
    return [gcloud, "projects", "describe", project]


def cmd_secret_describe(gcloud: str, project: str, name: str) -> list:
    return [gcloud, "secrets", "describe", name, "--project", project]


def cmd_secret_create(gcloud: str, project: str, name: str) -> list:
    return [gcloud, "secrets", "create", name, "--project", project,
            "--replication-policy", "automatic", "--labels", SECRET_LABELS]


def cmd_secret_add_version(gcloud: str, project: str, name: str) -> list:
    # "-" means: read the value from standard input.
    return [gcloud, "secrets", "versions", "add", name, "--project", project,
            "--data-file=-"]


def cmd_secret_access(gcloud: str, project: str, name: str) -> list:
    return [gcloud, "secrets", "versions", "access", "latest",
            "--secret", name, "--project", project]


def preflight(gcloud: str, project: str) -> None:
    """Check gcloud is signed in and can read the project."""
    code, out, err = run(cmd_auth_list(gcloud), timeout=GCLOUD_TIMEOUT)
    if code != 0:
        raise Fail("gcloud could not list its accounts:\n  "
                   + (err or f"exit code {code}"))
    if not out:  # the account itself is not shown
        raise Fail("gcloud is not signed in. Run 'gcloud auth login' and "
                   "run this again.")
    code, out, err = run(cmd_project_describe(gcloud, project),
                         timeout=GCLOUD_TIMEOUT)
    if code != 0:
        raise Fail(f"gcloud cannot read the project {project}. Check the "
                   "project id, and that the account gcloud is signed in "
                   "with can see it:\n  " + (err or f"exit code {code}"))


def secret_exists(gcloud: str, project: str, name: str) -> bool:
    code, out, err = run(cmd_secret_describe(gcloud, project, name),
                         timeout=GCLOUD_TIMEOUT)
    if code == 0:
        return True
    if "NOT_FOUND" in err or "NOT_FOUND" in out:
        return False
    raise Fail(f"looking for the secret {name} in the project {project} "
               "failed:\n  " + (err or out or f"exit code {code}"))


def check_nothing_exists(gcloud: str, project: str, names: list,
                         replace: bool) -> None:
    """Stop, before any App is made, if a secret is already stored."""
    existing = [name for name in names if secret_exists(gcloud, project, name)]
    if not existing:
        return
    listed = "\n".join(f"  - the secret {name} in the project {project}"
                       for name in existing)
    if replace:
        say("This already exists and will get a new version (--replace):\n"
            + listed)
        say("The App it holds now stays on GitHub until you delete it there.")
        say()
        return
    raise Fail("this already exists:\n" + listed + "\n"
               "Nothing was changed, and no App was created. Run again with "
               "--replace to replace it.")


def store_secret(gcloud: str, project: str, name: str, value: dict) -> None:
    """Create the secret when it is missing, then add the value as a version."""
    if not secret_exists(gcloud, project, name):
        must(cmd_secret_create(gcloud, project, name),
             f"creating the secret {name}", timeout=GCLOUD_TIMEOUT)
    # The value goes in on stdin so the key never shows on a command line
    # and never sits in a file.
    must(cmd_secret_add_version(gcloud, project, name),
         f"storing the secret {name}",
         stdin=json.dumps(value).encode("utf-8"), timeout=GCLOUD_TIMEOUT)


def copy_runner_secret(gcloud: str, project: str, org: str,
                       replace: bool) -> str:
    """Store the runner App that is already in Secret Manager a second time,
    under the name core-stack's runner sets read. Returns that name.

    For Apps made before create-apps stored the second copy itself. Nothing
    of the value is printed, and it never sits on a command line.
    """
    name = arc_secret_name(org)
    if not secret_exists(gcloud, project, RUNNER_SECRET):
        raise Fail(f"the secret {RUNNER_SECRET} is not in the project "
                   f"{project}: there is no runner App to copy. Run this "
                   "without --arc-secret-only to make the Apps.")
    if secret_exists(gcloud, project, name) and not replace:
        raise Fail(f"the secret {name} already exists in the project "
                   f"{project}. Nothing was changed. Run again with "
                   "--replace to give it a new version.")
    code, out, err = run(cmd_secret_access(gcloud, project, RUNNER_SECRET),
                         timeout=GCLOUD_TIMEOUT)
    if code != 0:  # `out` could hold the value: only the error is shown
        raise Fail(f"reading the secret {RUNNER_SECRET} failed:\n  "
                   + (err or f"exit code {code}"))
    try:
        data = json.loads(out)["data"]
        value = {"data": {key: data[key] for key in RUNNER_KEYS}}
        stored_org = base64.b64decode(data["github_org_url"]).decode("utf-8")
    except (ValueError, KeyError, TypeError):
        raise Fail(f"the secret {RUNNER_SECRET} is not in the form this "
                   "script stores it in, so it was not copied.") from None
    wanted = f"https://github.com/{org}"
    if stored_org.rstrip("/").lower() != wanted.lower():
        raise Fail(f"the runner App in {RUNNER_SECRET} registers on "
                   f"{stored_org}, not on {wanted}. Give that organization "
                   "with --org. Nothing was changed.")
    store_secret(gcloud, project, name, value)
    return name


# --------------------------------------------------------------------------
# GitHub over HTTPS
# --------------------------------------------------------------------------

def github(method: str, path: str, what: str, token: str | None = None):
    """Call api.github.com. Returns the decoded JSON body (None if empty).

    `what` describes the call in error messages, so that a URL holding a
    one-time code is never printed.
    """
    request = urllib.request.Request(API + path, method=method)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if method == "POST":
        request.data = b""
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as reply:
            body = reply.read()
    except urllib.error.HTTPError as err:
        detail = ""
        try:
            detail = json.loads(err.read().decode("utf-8", "replace")).get("message", "")
        except (ValueError, AttributeError, OSError):
            pass
        raise GitHubError(err.code, f"{what}: GitHub answered {err.code}"
                          + (f" ({detail})" if detail else "")) from None
    except urllib.error.URLError as err:
        if isinstance(err.reason, ssl.SSLCertVerificationError):
            raise Fail(
                f"{what}: the HTTPS certificate of api.github.com could not be "
                "verified. Networks that inspect HTTPS traffic are not "
                "supported by this script.") from None
        raise NetworkError(f"{what}: could not reach GitHub ({err.reason})") from None
    except (TimeoutError, OSError) as err:
        raise NetworkError(f"{what}: could not reach GitHub ({err})") from None
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise Fail(f"{what}: GitHub sent an answer that is not JSON") from None


class GitHubError(Fail):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class NetworkError(Fail):
    pass


def check_org(org: str) -> str:
    """Check that `org` is a GitHub organization, not a personal account.

    Asks GitHub's public API, which needs no sign-in. Returns the name as
    GitHub writes it.
    """
    try:
        account = github("GET", f"/users/{urllib.parse.quote(org, safe='')}",
                         f"looking up {org} on GitHub") or {}
    except GitHubError as err:
        if err.status == 404:
            raise Fail(f"GitHub has no organization called {org}. Check the "
                       "spelling of --org.") from None
        raise
    if account.get("type") != "Organization":
        raise Fail(
            f"{org} is a personal GitHub account, not an organization. A "
            "GitHub organization is required: the runner registers on an "
            "organization, and a personal account cannot have one. Create an "
            "organization (it is free) at "
            "https://github.com/account/organizations/new, put your repos "
            "in it, and pass its name as --org.")
    return str(account.get("login") or org)


MAX_LISTED = 300  # repos read from one installation before giving up


def installation_repos(token: str) -> list:
    """The full names of the repos this installation token can see."""
    names: list = []
    page = 1
    while len(names) < MAX_LISTED:
        data = github("GET", f"/installation/repositories?per_page=100&page={page}",
                      "listing the repos the App is installed on", token=token)
        repos = (data or {}).get("repositories") or []
        names.extend(str(repo.get("full_name", "")) for repo in repos)
        if len(repos) < 100:
            break
        page += 1
    return names


def look_at_installations(jwt: str, with_repos: bool = True) -> list:
    """Every installation of the App, as GitHub reports it.

    Each is {"id", "account", "selection" ("all" or "selected"), "repos"
    (full names; not read when the selection is "all" or with_repos is
    False), "url" (the page where the repos are chosen)}.
    """
    found: list = []
    page = 1
    while True:
        installations = github("GET", f"/app/installations?per_page=100&page={page}",
                               "listing the App's installations", token=jwt) or []
        for installation in installations:
            inst_id = installation.get("id")
            if installation.get("suspended_at") or inst_id is None:
                continue
            entry = {
                "id": int(inst_id),
                "account": str((installation.get("account") or {}).get("login", "")),
                "selection": str(installation.get("repository_selection", "")),
                "url": str(installation.get("html_url", "")),
                "repos": [],
            }
            if with_repos and entry["selection"] != "all":
                grant = github("POST", f"/app/installations/{inst_id}/access_tokens",
                               "getting an installation token", token=jwt) or {}
                token = grant.get("token")
                if token:
                    try:
                        entry["repos"] = installation_repos(token)
                    finally:
                        # The token was only needed to look; hand it back.
                        try:
                            github("DELETE", "/installation/token",
                                   "revoking the installation token", token=token)
                        except Fail:
                            pass
            found.append(entry)
        if len(installations) < 100:
            return found
        page += 1


def judge_org_installation(found: list, org: str):
    """Is the runner App installed on the organization?

    Any choice of repositories is accepted: the App's work is on the
    organization, and on a repo it can read no more than metadata.

    Returns (installation id, the organization's name as GitHub writes it,
    "") when it is, and (None, None, what it is waiting for) when not.
    """
    here = [f for f in found if f["account"].lower() == org.lower()]
    if here:
        return here[0]["id"], here[0]["account"], ""
    if found:
        names = ", ".join(sorted(f["account"] for f in found))
        return None, None, (
            f"the App is installed on another account ({names}). It must be "
            f"installed on the organization {org}.")
    return None, None, (
        f"waiting for the App to be installed on the organization {org} ...")


def judge_installations(found: list, repos):
    """Is the App installed on the given repo or repos and on nothing else?

    `repos` is one "org/name" or a list of them, all of one organization.

    Returns (installation id, the repos' names as GitHub writes them, "")
    when it is, and (None, None, what is wrong and how to put it right) when
    not. For one repo the name is a string; for a list, a list.
    """
    several = not isinstance(repos, str)
    wanted_list = list(repos) if several else [repos]
    shown_wanted = ", ".join(wanted_list)
    only = "only" if len(wanted_list) == 1 else "and nothing else"
    if not found:
        return None, None, f"waiting for the App to be installed on {shown_wanted} ..."
    owner = wanted_list[0].split("/")[0].lower()
    here = [f for f in found if f["account"].lower() == owner]
    elsewhere = [f for f in found if f["account"].lower() != owner]
    if elsewhere:
        names = ", ".join(sorted(f["account"] for f in elsewhere))
        return None, None, (
            f"the App is installed on another account ({names}). It must be "
            f"installed on {shown_wanted} {only}: uninstall it there.")
    entry = here[0]
    fix = (f"\n  Change it here: {entry['url']}\n"
           '  Under "Repository access" choose "Only select repositories", '
           f"tick {shown_wanted} only, and Save.")
    if entry["selection"] == "all":
        return None, None, (
            "the App is installed on: All repositories.\n"
            f"  It must be installed on {shown_wanted} {only}." + fix)
    wanted = [w.lower() for w in wanted_list]
    extra = [r for r in entry["repos"] if r.lower() not in wanted]
    match = [r for r in entry["repos"] if r.lower() in wanted]
    if extra:
        shown = ", ".join(extra[:5]) + (" ..." if len(extra) > 5 else "")
        also = "also on" if match else "on"
        return None, None, (
            f"the App is installed {also}: {shown}.\n"
            f"  It must be installed on {shown_wanted} {only}." + fix)
    missing = [w for w in wanted_list
               if w.lower() not in [m.lower() for m in match]]
    if missing:
        return None, None, (
            f"the App is installed, but not on {', '.join(missing)}." + fix)
    return entry["id"], (match if several else match[0]), ""


def wait_for_installation(openssl: str, client_id: str, pem: str, judge,
                          with_repos: bool, wanted: str,
                          timeout_minutes: float):
    """Poll GitHub as the App until `judge` accepts its installations.

    judge(found) is judge_org_installation or judge_installations with its
    second argument filled in. `wanted` says, for the message on giving up,
    where the App should be installed. Returns (installation id, name).
    """
    deadline = time.monotonic() + timeout_minutes * 60
    folder = tempfile.mkdtemp(prefix="create-apps-")  # mode 0700
    keyfile = os.path.join(folder, "app.pem")
    try:
        # The key file exists only so openssl can sign with it.
        fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem.encode("utf-8"))

        def sign(data: bytes) -> bytes:
            try:
                done = subprocess.run(
                    [openssl, "dgst", "-sha256", "-sign", keyfile],
                    input=data, capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as err:
                raise Fail(f"openssl could not sign: {err}") from None
            if done.returncode != 0 or not done.stdout:
                raise Fail("openssl could not sign with the App's key:\n  "
                           + done.stderr.decode("utf-8", "replace").strip())
            return done.stdout

        last_note = ""
        while True:
            try:
                found = look_at_installations(build_jwt(client_id, sign),
                                              with_repos=with_repos)
                inst_id, name, note = judge(found)
                if inst_id is not None:
                    return int(inst_id), name
                if found:
                    note = "Not accepted: " + note + "\n  Checking again as you change it ..."
            except NetworkError as err:
                note = f"{err}; trying again ..."
            except GitHubError as err:
                if err.status == 401:
                    raise Fail(f"{err}\nGitHub refused the App's sign-in. Check "
                               "that this computer's clock is right.") from None
                if err.status not in (403, 404, 429) and err.status < 500:
                    raise
                note = f"{err}; trying again ..."
            if note != last_note:
                say(note)
                last_note = note
            if time.monotonic() >= deadline:
                raise Fail(
                    f"gave up after {timeout_minutes:g} minutes: the App is not "
                    f"installed on {wanted}.")
            time.sleep(POLL_SECONDS)
    finally:
        for remove, target in ((os.remove, keyfile), (os.rmdir, folder)):
            try:
                remove(target)
            except FileNotFoundError:
                pass
            except OSError as err:
                print(f"warning: could not delete {target}: {err}. "
                      "Delete it yourself.", file=sys.stderr)


# --------------------------------------------------------------------------
# The local listener for the App manifest flow
# --------------------------------------------------------------------------

class Listener(http.server.HTTPServer):
    start_page = ""
    state = ""
    code: str | None = None


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 10  # a stalled connection must not block the listener
    server: Listener

    def log_message(self, format, *args):  # noqa: A002 - keep the code out of logs
        pass

    def reply(self, status: int, page: str) -> None:
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - name set by http.server
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/":
            self.reply(200, self.server.start_page)
            return
        if url.path != "/callback":
            self.reply(404, build_message_page("Not found", "Nothing here."))
            return
        query = urllib.parse.parse_qs(url.query)
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        if not secrets.compare_digest(state.encode(), self.server.state.encode()):
            self.reply(400, build_message_page(
                "Not accepted", "The state value does not match this run."))
            return
        if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
            self.reply(400, build_message_page(
                "Not accepted", "GitHub sent no usable code."))
            return
        self.reply(200, build_message_page(
            "The App was created",
            "You can close this tab and go back to the terminal."))
        self.server.code = code


def create_app(template: dict, app_name: str, org: str,
               timeout_minutes: float) -> dict:
    """Run the manifest flow in the browser; return GitHub's App record."""
    state = secrets.token_urlsafe(32)
    server = Listener(("127.0.0.1", 0), Handler)
    try:
        port = server.server_address[1]
        local = f"http://127.0.0.1:{port}"
        manifest = build_manifest(template, app_name, f"{local}/callback")
        server.start_page = build_start_page(manifest, new_app_url(org, state))
        server.state = state
        server.timeout = 0.5

        say(f"Opening your browser to create the App '{app_name}'.")
        say(f"If it does not open, go to: {local}/")
        try:
            webbrowser.open(f"{local}/")
        except Exception:  # noqa: BLE001 - the URL is printed above
            pass

        deadline = time.monotonic() + timeout_minutes * 60
        while server.code is None:
            if time.monotonic() >= deadline:
                raise Fail(f"gave up after {timeout_minutes:g} minutes waiting "
                           "for you to create the App in the browser.")
            server.handle_request()
        code = server.code
    finally:
        server.server_close()  # the listener stops here, callback or not

    app = github("POST",
                 f"/app-manifests/{urllib.parse.quote(code, safe='')}/conversions",
                 "exchanging GitHub's code for the new App")
    for field in ("id", "slug", "client_id", "pem", "html_url"):
        if not (app or {}).get(field):
            raise Fail(f"GitHub's answer for the new App has no '{field}'.")
    return app


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------

def plan_apps(args: argparse.Namespace, org: str) -> list:
    """The Apps this run makes, in order. `org` is as GitHub writes it."""
    apps = [{
        "what": "runner App",
        "name": args.app_name or default_runner_app_name(org),
        "template": runner_manifest_template(),
        "secret": RUNNER_SECRET,
        "copies": [arc_secret_name(org)],
        "purpose": "It lets the bootstrap's runner, and the deploy runner "
                   "set core-stack installs on a cluster, register on the "
                   f"organization {org}.",
        "cd_repo": None,
        "repos": None,
    }]
    if args.cd_repo:
        apps.append({
            "what": "CD App",
            "name": args.cd_app_name or default_cd_app_name(org),
            "template": cd_manifest_template(),
            "secret": CD_SECRET,
            "copies": [],
            "purpose": "It lets Argo CD read your CD repo, and the workflows "
                       "write to it.",
            "cd_repo": args.cd_repo,
            "repos": [args.cd_repo],
        })
    if args.record_repo:
        apps.append({
            "what": "record App",
            "name": args.record_app_name or default_record_app_name(org),
            "template": record_manifest_template(),
            "secret": RECORD_SECRET,
            "copies": [],
            "purpose": "It lets this repo's workflows commit the cluster "
                       "files and records, and read your copy of core-stack.",
            "cd_repo": None,
            "repos": list(args.record_repo),
        })
    names = [app["name"].lower() for app in apps]
    for app in apps:
        if names.count(app["name"].lower()) > 1:
            raise Fail(f"two Apps would be called '{app['name']}'. Give one "
                       "of them another name with --app-name, --cd-app-name "
                       "or --record-app-name.")
    return apps


def explain(plan: dict, org: str, number: int, total: int) -> None:
    """Say what the two browser steps will ask, before the browser hides the
    terminal."""
    say(f"App {number} of {total}: the {plan['what']} '{plan['name']}'.")
    say(plan["purpose"])
    say("This takes two steps in your browser, one straight after the other.")
    say()
    say(f"  1. Create the App. GitHub shows '{plan['name']}' with its settings")
    say('     filled in. Click "Create GitHub App".')
    if plan["repos"]:
        one = len(plan["repos"]) == 1
        say('  2. Install the App. Choose "Only select repositories" and '
            f"tick only {'this one' if one else 'these'}:")
        for repo in plan["repos"]:
            say(f"       - {repo}")
        say('     Then click "Install". Any other choice is not accepted: the')
        say(f"     App must reach {'this one repo' if one else 'these repos'} "
            "and nothing else.")
    else:
        say(f"  2. Install the App on the organization {org}. Choose "
            '"Only select')
        say('     repositories" and pick your copy of this repo '
            "(gkemanager-bootstrap).")
        say('     Then click "Install". The App can read nothing in that repo '
            "but its")
        say("     name and settings; its work is registering runners on the")
        say("     organization.")
    say()


def make_app(plan: dict, org: str, tools: dict, project: str,
             args: argparse.Namespace, created: list) -> dict:
    """Create one App, have it installed, and store it. Returns a summary."""
    # 1. Create the App in the browser.
    app = create_app(plan["template"], plan["name"], org, args.timeout_minutes)
    record = {"what": plan["what"], "slug": app["slug"],
              "url": app_settings_url(org, app["slug"]),
              "secret": plan["secret"], "stored": False}
    created.append(record)
    say(f"Created the App {app['slug']}.")

    # 2. Have it installed.
    install_url = f"https://github.com/apps/{app['slug']}/installations/new"
    say()
    if plan["repos"]:
        say('Now install it: choose "Only select repositories" and tick only '
            f"{'this one' if len(plan['repos']) == 1 else 'these'}:")
        for repo in plan["repos"]:
            say(f"  - {repo}")
    else:
        say(f"Now install it on the organization {org}: choose "
            '"Only select repositories"')
        say("and pick your copy of this repo (gkemanager-bootstrap).")
    say(f"If the browser does not open, go to: {install_url}")
    try:
        webbrowser.open(install_url)
    except Exception:  # noqa: BLE001 - the URL is printed above
        pass

    if plan["cd_repo"]:
        cd_repo = plan["cd_repo"]
        installation_id, cd_repo = wait_for_installation(
            tools["openssl"], app["client_id"], app["pem"],
            lambda found: judge_installations(found, cd_repo),
            True, f"{cd_repo} alone", args.timeout_minutes)
        say(f"The App is installed on {cd_repo} and nothing else "
            f"(installation {installation_id}).")
        value = build_cd_secret(app["id"], installation_id, app["pem"])
    elif plan["repos"]:
        repos = plan["repos"]
        installation_id, repos = wait_for_installation(
            tools["openssl"], app["client_id"], app["pem"],
            lambda found: judge_installations(found, repos),
            True, f"{', '.join(repos)} and nothing else", args.timeout_minutes)
        say(f"The App is installed on {', '.join(repos)} and nothing else "
            f"(installation {installation_id}).")
        value = build_cd_secret(app["id"], installation_id, app["pem"])
    else:
        installation_id, org = wait_for_installation(
            tools["openssl"], app["client_id"], app["pem"],
            lambda found: judge_org_installation(found, org),
            False, f"the organization {org}", args.timeout_minutes)
        say(f"The App is installed on the organization {org} "
            f"(installation {installation_id}).")
        value = build_runner_secret(app["id"], installation_id, app["pem"], org)

    # 3. Store it in Secret Manager. Nothing is stored on GitHub.
    store_secret(tools["gcloud"], project, plan["secret"], value)
    record["stored"] = True
    say(f"Stored the {plan['what']} as the secret {plan['secret']}.")
    # The same App again, where core-stack's runner sets read it. After the
    # first copy: if this fails the App is still complete for the bootstrap,
    # and --arc-secret-only stores this copy later.
    for copy in plan["copies"]:
        store_secret(tools["gcloud"], project, copy, value)
        say(f"Stored it a second time as the secret {copy}, for the deploy "
            "runner set on a cluster.")
    return {"what": plan["what"], "name": app.get("name") or plan["name"],
            "html_url": app["html_url"], "client_id": app["client_id"],
            "installation_id": installation_id, "secret": plan["secret"],
            "copies": list(plan["copies"]),
            "repos": plan["repos"],
            "settings_url": app_settings_url(org, app["slug"])}


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="create-apps.sh",
        description=(
            "Create the private GitHub Apps the bootstrap needs under your "
            "GitHub organization, wait for you to install each one, and "
            "store it in Google Secret Manager in your shared services "
            "project. Needs no GitHub sign-in."),
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--org", required=True, type=parse_org, metavar="NAME",
                        help="your GitHub organization: the Apps are created "
                             "under it. A personal account is not supported")
    parser.add_argument("--project", type=parse_project, metavar="ID",
                        default=os.environ.get("SHARED_PROJECT") or None,
                        help="the id of your shared services project on "
                             "Google Cloud, where the secrets are stored "
                             "(default: the SHARED_PROJECT environment "
                             "variable)")
    parser.add_argument("--cd-repo", type=parse_repo, metavar="ORG/NAME",
                        help="your CD repo: also make the CD App and have it "
                             "installed on this repo only (default: make the "
                             "runner App only)")
    parser.add_argument("--app-name", metavar="NAME",
                        help="name of the runner App (default: "
                             "gom-runner-<org>)")
    parser.add_argument("--cd-app-name", metavar="NAME",
                        help="name of the CD App (default: gom-cd-<org>)")
    parser.add_argument("--record-repo", type=parse_repo, metavar="ORG/NAME",
                        action="append",
                        help="also make the record App, which commits this "
                             "repo's cluster files and records: your copy of "
                             "this repo. Give the flag again for your private "
                             "copy of core-stack, which the workflows read as "
                             "the same App. Installed on these repos only")
    parser.add_argument("--record-app-name", metavar="NAME",
                        help="name of the record App (default: "
                             "gom-record-<org>)")
    parser.add_argument("--timeout-minutes", type=float, default=15,
                        metavar="N",
                        help="how long to wait for you in the browser, at "
                             "each of the two steps (default: 15)")
    parser.add_argument("--no-prompt", action="store_true",
                        help="do not wait for Enter before opening the "
                             "browser")
    parser.add_argument("--replace", action="store_true",
                        help="allow replacing a secret that is already stored")
    parser.add_argument("--arc-secret-only", action="store_true",
                        help="make no App: store the runner App that is "
                             "already in Secret Manager a second time, as "
                             "gkemanager-global-arc-global-arc-runner-<org>, where "
                             "core-stack's runner sets read it. For Apps "
                             "made before this script stored that copy")
    args = parser.parse_args(argv)
    if not args.project:
        parser.error("give the shared services project id with --project, or "
                     "set the SHARED_PROJECT environment variable")
    if args.timeout_minutes <= 0:
        parser.error("--timeout-minutes must be more than 0")
    if args.arc_secret_only and (args.cd_repo or args.record_repo
                                 or args.app_name):
        parser.error("--arc-secret-only makes no App: leave out --cd-repo, "
                     "--record-repo and --app-name")
    for flag, name in (("--app-name", args.app_name),
                       ("--cd-app-name", args.cd_app_name),
                       ("--record-app-name", args.record_app_name)):
        if name is not None and not 1 <= len(name) <= APP_NAME_MAX:
            parser.error(f"{flag} must be 1 to {APP_NAME_MAX} characters")
    if args.cd_app_name is not None and not args.cd_repo:
        parser.error("--cd-app-name is only used with --cd-repo")
    if args.cd_repo and args.cd_repo.split("/")[0].lower() != args.org.lower():
        parser.error(
            f"{args.cd_repo} does not belong to the organization {args.org}. "
            "The Apps are private, and a private App can only be installed "
            "on the account that owns it, so the CD repo must be in the "
            "organization. A repo under a personal account is not supported")
    if args.record_app_name is not None and not args.record_repo:
        parser.error("--record-app-name is only used with --record-repo")
    for repo in args.record_repo or []:
        if repo.split("/")[0].lower() != args.org.lower():
            parser.error(
                f"{repo} does not belong to the organization {args.org}. The "
                "Apps are private, and a private App can only be installed "
                "on the account that owns it")
    if args.record_repo and len({r.lower() for r in args.record_repo}) != len(args.record_repo):
        parser.error("--record-repo names the same repo twice")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    created: list = []
    done: list = []
    try:
        # 1. Preflight: the programs, gcloud's sign-in, the project, the
        # organization.
        tools = find_tools()
        project = args.project
        preflight(tools["gcloud"], project)
        if args.arc_secret_only:
            name = copy_runner_secret(tools["gcloud"], project, args.org,
                                      args.replace)
            say(f"Stored the runner App a second time as the secret {name}, "
                f"in the project {project}.")
            say("core-stack's deploy runner set reads it there (install_arc "
                "in the stack file).")
            return 0
        org = check_org(args.org)
        plans = plan_apps(args, org)

        # 2. Never overwrite silently. This comes before any App is created.
        check_nothing_exists(
            tools["gcloud"], project,
            [name for plan in plans
             for name in [plan["secret"], *plan["copies"]]], args.replace)

        # 3. One App at a time: explain, pause, create, install, store.
        for number, plan in enumerate(plans, start=1):
            if number > 1:
                say()
            explain(plan, org, number, len(plans))
            if not args.no_prompt:
                try:
                    input("Press Enter to open the browser. ")
                except EOFError:
                    say()  # no keyboard attached: carry on as --no-prompt would
            done.append(make_app(plan, org, tools, project, args, created))
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        leftover(created)
        return 130
    except Fail as err:
        print(f"error: {err}", file=sys.stderr)
        leftover(created)
        return 1

    # 4. Summary. The keys are not shown.
    say()
    say("Done.")
    for app in done:
        say(f"  The {app['what']}: {app['name']}  {app['html_url']}")
        say(f"    Client ID:        {app['client_id']}")
        say(f"    Installation ID:  {app['installation_id']}")
    say(f"Stored in Secret Manager, in the project {project}:")
    for app in done:
        say(f"  - {app['secret']}")
        for copy in app["copies"]:
            say(f"  - {copy} (the {app['what']} again, for the deploy "
                "runner set on a cluster)")
    say("Nothing is stored on GitHub.")
    for app in done:
        if app["secret"] != RECORD_SECRET:
            continue
        say()
        say("The record App is read from Secret Manager by this repo's workflows,")
        say("on the runner: there is no variable or secret to set on GitHub.")
    say()
    say("Next (README, \"Try it from nothing\", steps 3 and 4): copy the two example")
    say("files to shared-services/shared-services.json and")
    say("environments/<environment>.json, set your values, and commit and push them.")
    say("Then: bash scripts/shared-services.sh apply, which makes the network and the")
    say("runner from those two files.")
    return 0


def leftover(created: list) -> None:
    """After a failure, say what is left behind on GitHub."""
    if not created:
        return
    stored = [app for app in created if app["stored"]]
    loose = [app for app in created if not app["stored"]]
    for app in stored:
        print(f"The {app['what']} {app['slug']} was created and is stored as "
              f"the secret {app['secret']}. It is complete.", file=sys.stderr)
    for app in loose:
        print(
            f"The {app['what']} {app['slug']} was already created on GitHub "
            "but is not stored. Its private key was only held by this run, "
            "so it cannot be finished later.\n"
            f"Delete the App at {app['url']}/advanced", file=sys.stderr)
    if loose:
        print("Then run the script again (with --replace if part of it was "
              "stored).", file=sys.stderr)
    if stored:
        print("A new run makes every App again, the stored one too, and "
              "needs --replace. Delete the stored App as well before you "
              "run again, at:", file=sys.stderr)
        for app in stored:
            print(f"  {app['url']}/advanced", file=sys.stderr)


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        sys.exit("error: this script needs Python 3.11 or newer.")
    sys.exit(main())
