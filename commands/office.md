---
description: Open, set up or check the agents-office view of your Claude sessions
argument-hint: "[setup|status|pause|resume|doctor|clear|key rotate]"
allowed-tools: Bash, AskUserQuestion
---

You run the agents-office plugin's command for the user. The launcher is:

`"${CLAUDE_PLUGIN_ROOT}/hooks/office"`

The user's arguments: `$ARGUMENTS`

Rules:

- Run only the launcher, with the subcommand below. Show its output to the user as it is, without rewording numbers or paths.
- Never ask for, print or pass a Cloud token. The token is set with `claude plugin configure agents-office` (the `cloud_token` option) and reaches the hooks only.
- The first run builds a Python venv under `~/.agents-office/venv`; that can take a minute. Use a Bash timeout of at least 300000 ms for `setup`.

What to run:

- No arguments: `"${CLAUDE_PLUGIN_ROOT}/hooks/office" open`, then give the user the URL it prints. If it says setup has not run, offer `setup`.
- `setup`:
  1. Ask the user with AskUserQuestion: Local (the office runs on this machine, on 127.0.0.1) or Cloud (a hosted office: URL and token).
  2. Ask for the office name. Default: `AW's Office`. At most 40 characters, no `<` or `>`.
  3. Local: run `"${CLAUDE_PLUGIN_ROOT}/hooks/office" setup --mode local --name '<name>' --open`. Put the name in single quotes and write any single quote inside it as `'\''`.
     Cloud: ask for the hub URL (https only) and the hub's public key (base64; from the hub operator; see docs/INSTALL.md), then run `"${CLAUDE_PLUGIN_ROOT}/hooks/office" setup --mode cloud --name '<name>' --cloud-url '<url>' --hub-key '<key>'`, and tell the user to set the token with `claude plugin configure agents-office`.
  4. Add `--dj` only if the user asks for the rooftop DJ (off by default). Add `--privacy metadata` only if the user asks for hashed project names.
- `status`, `pause`, `resume`, `doctor`, `clear`, `key rotate`: run `"${CLAUDE_PLUGIN_ROOT}/hooks/office" <the same words>`.
- Anything else: show the list above and stop.
