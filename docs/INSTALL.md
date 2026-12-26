# Install

agents-office can be installed two ways. Both give you the same engine; the plugin path also wires it into Claude Code.

## From PyPI

```bash
pip install agents-office            # engine and bundled frontend
pip install "agents-office[web]"     # plus the HTTP ingest route
```

Requires Python 3.11 or newer. Optional extras: `web` (FastAPI ingest), `re2` (linear-time world rules), `keyring` (OS key custody).

## As a Claude Code plugin

```text
/plugin marketplace add https://github.com/fredericowu/agents-office
/plugin install agents-office@agents-office
```

The first command registers this repository as a marketplace (named `agents-office`). The second installs the
`agents-office` plugin from it (`<plugin>@<marketplace>`). Update with `/plugin marketplace update agents-office`.
On Claude Code 2.1.275 or later the one-step form `/plugin install agents-office --marketplace https://github.com/fredericowu/agents-office` also works.

While the repository is private, the machine must have GitHub access to it. Once it is public, no extra setup is needed.

The plugin version always equals the PyPI version; CI fails if they drift (`scripts/check_release.py`).

## Optional, after launch: the official Anthropic plugin directory

Submitting to Anthropic's directory is optional and is not needed for the marketplace install above. Process as documented at
<https://code.claude.com/docs/en/plugins/publish> (section "Submit to Anthropic's directory"), checked 2026-12-26:

1. Run `claude plugin validate . --profile directory --strict` and fix what it reports
   (today it warns that the plugin has no icon: a square PNG, 512 to 2048 px, under 2 MB).
2. Work through the pre-submission checklist: <https://claude.com/docs/plugins/pre-submission-checklist>.
3. Review which components load outside Claude Code: <https://claude.com/docs/plugins/platform-support>.
4. Submit in the developer portal: <https://claude.ai/directory/manage>. It needs a paid claude.ai plan
   (on Team or Enterprise, a role allowed to submit, such as Owner) and a GitHub repository that holds the plugin.

The `claude-plugins-official` marketplace is separate and does not take submissions through the portal. Re-check the
linked pages before submitting; the process may change.
