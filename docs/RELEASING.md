# Releasing

A release is a tag `vX.Y.Z`. The workflow `.github/workflows/release.yml` then runs the tests, builds the sdist and
wheel, and attaches both, with a `SHA256SUMS` file, to the GitHub Release for that tag. That path needs nothing
outside this repository.

PyPI is a separate, opt-in path. The TestPyPI dry run and the PyPI publish run only when the repository variable
`PYPI_PUBLISH` is `true` (Settings, Secrets and variables, Actions, Variables). While it is unset, both jobs are
skipped and the release still succeeds. Set it once both trusted publishers below are registered.
Publishing uses PyPI Trusted Publishing (OIDC). No token or password is stored in the repository, in a secret or in
the workflow. Nothing in the release workflow runs for pull requests.

## One version

`[project].version` in `pyproject.toml` is the single source. `plugins/agents-office/.claude-plugin/plugin.json` must carry
the same value, and the tag must be `v` plus that value. `python scripts/check_release.py [TAG]` checks all of it; it runs in
the test suite, in `release-check.yml` on every pull request, and at the start of the release workflow.

## Cutting a release

1. Bump the version in `pyproject.toml` and in `plugins/agents-office/.claude-plugin/plugin.json`. Open a pull request; `release-check` and the test matrix must pass.
2. After merge: `git tag vX.Y.Z <merge commit> && git push origin vX.Y.Z`.
3. The `Attach to the GitHub Release` job creates the release and uploads the wheel, the sdist and `SHA256SUMS`.
4. With `PYPI_PUBLISH` set: the TestPyPI job runs (check https://test.pypi.org/project/agents-office/), then the PyPI
   job waits for the reviewer on the `pypi` environment. Approve it in the Actions run.
5. Verify: install the release wheel (or `pip install agents-office==X.Y.Z` once on PyPI) in a clean environment,
   and `/plugin marketplace update agents-office`.
6. While the package is not on PyPI, the install line in `README.md`, `docs/INSTALL.md`,
   `plugins/agents-office/README.md` and `plugins/agents-office/commands/office.md` names the release wheel by version.
   Update it to the new version in the bump pull request; `check_release.py` fails while one still names another version.

To redo the GitHub Release step for a tag that already exists (a failed run, or a tag pushed before this path
existed), run the workflow by hand: Actions, Release, "Run workflow", with the tag. `dry_run` (on by default) builds
and lists the files without uploading. A file already attached to a release is never replaced, so a hash someone
pinned keeps matching; to re-publish a file, delete it from the release first.

A version that reached PyPI can never be re-uploaded. Fix forward with a new version.

## Release smoke (alert only)

An external smoke suite installs the published plugin into a throwaway environment and checks the production office. It
lives in a separate private repository, which this repository does not name. Two jobs here start it with a
`workflow_dispatch`; neither is a gate:

- `smoke-dispatch` in `release.yml` runs after `Attach to the GitHub Release`, with the tag as the ref. It runs only for a tag
  push, on the first attempt: a `workflow_dispatch` run (dry run or a re-run for an existing tag) and "Re-run jobs" skip it.
  Nothing waits on it; the PyPI jobs do not depend on it.
- `.github/workflows/smoke-dispatch.yml` runs on every push to `master` that touches `plugins/**` or
  `.claude-plugin/marketplace.json`, with `ref=master`: the marketplace serves the default branch, so a plugin or
  marketplace change reaches users on merge, not on the tag.

Both call `scripts/smoke_dispatch.sh`, which reads two repository **secrets** (Settings, Secrets and variables, Actions,
Secrets):

| Secret | Value |
|---|---|
| `SMOKE_DISPATCH_TOKEN` | A fine-grained personal access token. Resource owner: the smoke repository's owner. Repository access: **only** the smoke repository. Repository permissions: **Actions: Read and write** (Metadata: Read is added automatically). Nothing else. |
| `SMOKE_REPO` | The smoke repository as `owner/name`. A secret rather than a variable on purpose: a variable's value is printed in the step's `env:` block in the public log, a secret is masked. |

When either secret is absent, or the dispatch is refused (an expired token, a missing permission), the step prints a
warning and passes. A red smoke never fails a release or a push here; it reports in the smoke repository. The token
expires: rotate it before its expiry date, or the dispatch starts warning. While the secrets are unset, the smoke
repository's own release poll still picks up new releases, with more delay.

## CLI smoke (per adapter)

`.github/workflows/cli-smoke.yml` smokes every non-Claude CLI adapter (codex, antigravity, opencode) in this repository, on
every release tag, daily, by hand, and on a pull request that touches an adapter. It needs no secret and no credential: for
each CLI, `scripts/cli_smoke.py` makes a throwaway HOME, seeds a config file of the user's own, runs `office setup` for a
self-hosted office and starts it, runs `office <cli> install`, feeds the adapter's recorded session
(`tests/fixtures/adapters/<cli>/session.json`) through the stable copy `$AGENTS_OFFICE_HOME/bundle/hooks/office`, checks the
batches reached the office sealed and that the office shows `cc:<cli>.<project>` with `cli=<cli>`, runs `status`, then
`uninstall`, and checks every file in that HOME is byte for byte what it was. Each leg uploads `cli-smoke-<cli>` (a JSON
report and a screenshot of the office, after checking the page shows no token or seed; kept 14 days).

A CLI whose adapter is not in the build is a skipped job, with the reason in the `plan` job's summary; a new adapter gets
its leg by being registered (`agents_office.adapters.NAMES`) with a fixture, and an entry in `scripts/cli_smoke.py`'s `CLIS`
(`tests/test_cli_smoke.py` fails until it has one).

Each leg then runs a real session of the CLI's own binary (`--real-session`): the leg installs it (Codex
`@openai/codex@0.180.0` and OpenCode `opencode-linux-x64@1.19.6` from npm, pinned; Antigravity `agy` from its vendor's
installer script, unpinned), and `scripts/cli_smoke.py` points it at the committed mock model `scripts/mock_model.py`
(deterministic, local, accepts any key, logs no key and no prompt), which speaks OpenAI Responses (Codex), OpenAI Chat
Completions (OpenCode) and Gemini (Antigravity in its API-key mode). The provider config is written into the throwaway HOME
before the install, one prompt runs in a project folder outside HOME, and the mock answers with one shell tool call and then
a reply. The same checks run on the real hooks (sealed delivery, `cc:<cli>.agents-office-smoke` with `cli=<cli>`, status,
byte for byte uninstall of the files there before the install and of the ones the install wrote; files the CLI wrote for
itself are listed, not compared), plus: the CLI exited 0, the mock served the tool call and the reply, and the CLI fired the
office's hooks. `<cli>-real-report.json` records the hook names the real CLI fired (`fired`) and the wired ones it did not
(`not_fired`, events this session does not provoke, such as permission prompts or subagents). Codex and OpenCode legs
require the binary (`require_binary`): a failed install fails the leg. An Antigravity install that fails is a skipped step.

Run one leg locally with `python scripts/cli_smoke.py antigravity --screenshot` (add `--real-session` with the binary on PATH)
after `pip install -e ".[local]" playwright` and `python -m playwright install chromium`.

## Owner-only checklist (done once, by the project owner, never by automation)

- [ ] PyPI account with 2FA enabled (authenticator app or security key); recovery codes stored offline.
- [ ] TestPyPI account with 2FA enabled (separate account from PyPI).
- [ ] Project name `agents-office` is free on both indexes. Reserve it with a pending publisher (below); it is claimed by the first successful publish.
- [ ] PyPI trusted publisher: pypi.org, Account settings, Publishing, "Add a new pending publisher". Project `agents-office`,
      owner: the GitHub owner in this repository's URL, repository `agents-office`, workflow `release.yml`, environment `pypi`.
- [ ] TestPyPI trusted publisher: same on test.pypi.org, environment `testpypi`.
- [ ] GitHub repository, Settings, Environments: create `pypi` with a required reviewer (the owner) and a deployment
      branch/tag rule of `v*`; create `testpypi` with a `v*` tag rule.
- [ ] GitHub repository, Settings, Actions: leave "Send write tokens to workflows from fork pull requests" off.
- [ ] Before the first tag: confirm the repository is public, or accept that the plugin marketplace install needs GitHub access to a private repo.
- [ ] Optional, post launch: the Anthropic directory submission described in `docs/INSTALL.md`.
- [ ] Optional: the release smoke secrets `SMOKE_DISPATCH_TOKEN` and `SMOKE_REPO` (see "Release smoke" above).

Private repositories on a free GitHub plan do not support environment required reviewers. If the repository is still
private on such a plan, make it public first (E18) or the `pypi` gate cannot be enforced.
