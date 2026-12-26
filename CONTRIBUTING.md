# Contributing

## Commit messages and PR titles

Commits follow [Conventional Commits](https://www.conventionalcommits.org/), enforced on every pull
request by `.github/workflows/commitlint.yml` (config: `commitlint.config.js`, extending
`@commitlint/config-conventional`). The check covers each commit in the PR and the PR title, because a
squash merge uses the title as the commit message.

Format: `type(optional-scope): subject`

| Type | Use for |
|---|---|
| `feat` | a new capability |
| `fix` | a bug fix |
| `docs` | documentation only |
| `style` | formatting, no behaviour change |
| `refactor` | restructuring without a feature or fix |
| `perf` | a performance improvement |
| `test` | adding or correcting tests |
| `build` | packaging and dependencies |
| `ci` | workflows and repository tooling |
| `chore` | anything else that ships no product change |
| `revert` | reverting an earlier commit |

Rules in force: lower-case type, non-empty subject with no trailing period, header up to 100 characters,
blank line before the body, body and footer lines up to 100 characters. A breaking change is marked `!`
after the type or a `BREAKING CHANGE:` footer.

Check locally: `npm ci --ignore-scripts && echo "feat: example" | npx --no-install commitlint`.

## Security scan

`.github/workflows/security-scan.yml` runs gitleaks and trufflehog over the git history on every pull
request, on pushes to `master`, weekly, and on demand. `.gitleaks.toml` extends the default gitleaks rules
with this repository's denylist: internal hosts and private addresses, workspace and home paths, email
addresses, internal token prefixes and private account or organisation names. Do not weaken a rule to make
a change pass. An allowlist entry needs a written reason and must be as narrow as possible.

Run the same scan locally: `scripts/scan.sh` (full history) or `scripts/scan.sh <base-sha>` (a range). It
downloads checksum-pinned tool binaries into `.scan-bin/` and never prints a matched value.

If a scan reports a real secret, do not paste it anywhere: rotate it, then report the commit and file only.

## Optional local hooks

`.pre-commit-config.yaml` wires gitleaks and commitlint into `pre-commit`. It is optional; CI does not
depend on it.

## Pull requests and CI

Every pull request runs `Test` (four platform legs plus the plugin validator, summarised by the `test`
check), `Release check`, `Security scan` and `Commitlint`, then `Code Review`: one automated review of
the change, after which a green PR is squash-merged. Every job runs on GitHub-hosted runners. A pull
request from a fork runs the same checks with no secrets and is never sent to the automated reviewer;
a maintainer reviews and merges it.
