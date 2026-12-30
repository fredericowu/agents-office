#!/usr/bin/env bash
# Start the external release smoke (alert only). Used by release.yml (ref = the tag) and smoke-dispatch.yml (ref = master).
#
#   SMOKE_DISPATCH_TOKEN=... SMOKE_REPO=owner/name scripts/smoke_dispatch.sh <ref> <reason>
#
# This script never fails its caller: a missing token or repo, a bad ref, or a refused dispatch is a ::warning:: and exit 0.
# The smoke repository is not named in this repository. Its name and the token both come from secrets (masked in logs),
# and nothing gh prints is echoed, so neither reaches a public log. See docs/RELEASING.md, "Release smoke".
set -uo pipefail

ref="${1:-}"
reason="${2:-}"
token="${SMOKE_DISPATCH_TOKEN:-}"
repo="${SMOKE_REPO:-}"

warn() { echo "::warning title=release smoke not started::$1 The smoke is alert only; this run is not affected."; exit 0; }

[ -n "$token" ] || warn "Secret SMOKE_DISPATCH_TOKEN is not set."
[ -n "$repo" ] || warn "Secret SMOKE_REPO is not set."
echo "::add-mask::$repo"   # belt and braces: a secret is masked already, the name must never show even if it moves to a variable
printf '%s' "$repo" | grep -Eq '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$' || warn "SMOKE_REPO is not in owner/name form."
printf '%s' "$ref" | grep -Eq '^(v[0-9]+\.[0-9]+\.[0-9]+|master)$' || warn "Ref '$ref' is not a vX.Y.Z tag or master."
command -v gh >/dev/null 2>&1 || warn "gh is not installed on this runner."
reason="$(printf '%s' "$reason" | tr -cd 'A-Za-z0-9 ._:/@+=-' | head -c 200)"

# One retry after a short backoff: a dispatch is a single API call, so a transient 5xx should not cost the smoke.
for attempt in 1 2; do
  if GH_TOKEN="$token" gh workflow run smoke.yml -R "$repo" -f ref="$ref" -f reason="$reason" >/dev/null 2>&1; then
    echo "release smoke dispatched for $ref (attempt $attempt)"
    { echo "Release smoke dispatched for \`$ref\` (alert only)."; } >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    exit 0
  fi
  [ "$attempt" = 1 ] && sleep "${SMOKE_DISPATCH_BACKOFF_S:-10}"
done
# gh's own error text is not printed: it can name the repository. Check the token's scope and expiry (docs/RELEASING.md).
warn "The dispatch was refused or failed twice (token expired, wrong permission, or the smoke workflow is missing)."
