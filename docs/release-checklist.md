# Release checklist

Owner steps. These are listed here for the repository owner to perform; the workflows do not change
repository settings.

## Required status checks

Add these checks to the protection of `master` (or the equivalent ruleset) so a pull request cannot merge
while any is red or missing:

- [ ] `linux-x64`, `linux-arm64`, `macos-arm64`, `macos-x64` (workflow `Test`)
- [ ] `gitleaks + trufflehog` (workflow `Security scan`)
- [ ] `commitlint` (workflow `Commitlint`)

Branch protection and rulesets on a private repository need a plan that supports them; they take effect once
the plan allows it or the repository is public.

## Before publishing

- [ ] `scripts/scan.sh` is clean on the full history of a fresh clone of the remote.
- [ ] Every `.gitleaks.toml` allowlist entry still has a reason and is still needed.
- [ ] Weekly `Security scan` run is green.
