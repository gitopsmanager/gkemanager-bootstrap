#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# A token as a GitHub App kept in Secret Manager: the step behind
# .github/actions/app-token. Runs on the runner, as the runner's own identity.
#
# Environment:
#   SECRET            the secret's name (default gom-record-github-app), holding
#                     {"data":{"githubAppID","githubAppInstallationID",
#                     "githubAppPrivateKey"}}, each value base64, as
#                     scripts/create-apps.sh stores it
#   SECRETS_PROJECT   the shared services project (else GOM_SECRETS_PROJECT,
#                     which the runner sets)
#   REPOSITORIES      repo names, comma-separated: the token is for these
#                     alone. Empty: every repo the App is installed on
#   GITHUB_OUTPUT     where token=<token> is written
#
# The key is written to a file only this user can read, in a temp folder that
# is removed when the script ends, and is used once to sign. Nothing of the
# App is printed; the token is masked before it is written.
set -euo pipefail

SECRET="${SECRET:-gom-record-github-app}"
project="${SECRETS_PROJECT:-${GOM_SECRETS_PROJECT:-}}"
REPOSITORIES="${REPOSITORIES:-}"

for tool in gcloud openssl curl python3; do
  command -v "$tool" >/dev/null 2>&1 || { echo "::error::$tool is not on the runner."; exit 1; }
done
[ -n "$project" ] || { echo "::error::The runner does not say where its secrets are (GOM_SECRETS_PROJECT), and no SECRETS_PROJECT setting was read."; exit 1; }

repos_json=$(python3 -c 'import json, re, sys
names = [n.strip() for n in re.split(r"[,\n]", sys.argv[1]) if n.strip()]
bad = [n for n in names if not re.fullmatch(r"[A-Za-z0-9._-]+", n)]
if bad:
    sys.exit("not a repo name: " + ", ".join(bad))
print(json.dumps({"repositories": names}) if names else "{}")' "$REPOSITORIES") ||
  { echo "::error::repositories must be repo names without their owner, comma-separated."; exit 1; }

work=$(mktemp -d "${RUNNER_TEMP:-/tmp}/app-token.XXXXXX")
chmod 700 "$work"
trap 'rm -rf "$work"' EXIT

where="Secret Manager, project $project"
stored=$(gcloud secrets versions access latest --secret "$SECRET" --project "$project" 2>"$work/read.err" || true)
if [ -z "$stored" ]; then
  echo "::error::Could not read the secret $SECRET in $where ($(tail -1 "$work/read.err" 2>/dev/null)). scripts/create-apps.sh with --record-repo makes the App and stores it there, and the runner's service account needs to read it."
  exit 1
fi
read_value() {
  printf '%s' "$stored" | python3 -c 'import base64, json, sys; sys.stdout.write(base64.b64decode(json.load(sys.stdin)["data"][sys.argv[1]]).decode())' "$1"
}
app_id=$(read_value githubAppID || true)
installation_id=$(read_value githubAppInstallationID || true)
[[ "$app_id" =~ ^[0-9]+$ && "$installation_id" =~ ^[0-9]+$ ]] ||
  { echo "::error::The secret $SECRET in $where has no App id or installation id."; exit 1; }
( umask 077; read_value githubAppPrivateKey > "$work/app.pem" )
[ -s "$work/app.pem" ] || { echo "::error::The secret $SECRET in $where has no private key."; exit 1; }
unset stored

# The App signs in with a short JWT (RS256) and asks for a token for its
# installation, narrowed to the repos named.
b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now=$(date +%s)
head=$(printf '{"alg":"RS256","typ":"JWT"}' | b64url)
body=$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' "$((now - 60))" "$((now + 540))" "$app_id" | b64url)
signature=$(printf '%s.%s' "$head" "$body" | openssl dgst -sha256 -sign "$work/app.pem" -binary | b64url)
rm -f "$work/app.pem"

# The JWT goes to curl on stdin, not on a command line.
answer=$(printf 'header = "Authorization: Bearer %s.%s.%s"\n' "$head" "$body" "$signature" | curl --silent --show-error \
  --config - --request POST \
  --header "Accept: application/vnd.github+json" --header "X-GitHub-Api-Version: 2022-11-28" \
  --data "$repos_json" \
  --write-out '\n%{http_code}' \
  "https://api.github.com/app/installations/$installation_id/access_tokens")
code=$(printf '%s' "$answer" | tail -n 1)
if [ "$code" != "201" ]; then
  message=$(printf '%s' "$answer" | sed '$d' | python3 -c 'import json,sys; print(json.load(sys.stdin).get("message",""))' 2>/dev/null || true)
  echo "::error::GitHub gave no token as the App in $SECRET (HTTP $code${message:+: $message}). Is the App still installed on ${REPOSITORIES:-its repos}?"
  exit 1
fi
token=$(printf '%s' "$answer" | sed '$d' | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
[ -n "$token" ] || { echo "::error::GitHub's answer held no token."; exit 1; }
echo "::add-mask::$token"
echo "token=$token" >> "$GITHUB_OUTPUT"
echo "A token was made as the App in the secret $SECRET, in $where${REPOSITORIES:+, for $REPOSITORIES}."
