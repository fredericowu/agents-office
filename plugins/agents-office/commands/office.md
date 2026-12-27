---
description: Open, set up or check the agents-office view of your Claude sessions
argument-hint: "[setup|status|disconnect|pause|resume|doctor|clear|key rotate]"
allowed-tools: Bash, AskUserQuestion
---

You run the agents-office plugin's command for the user. The command is `agents-office-plugin`, from the agents-office
package the user installs once. This plugin never installs anything.

The user's arguments: `$ARGUMENTS`

First check that the package is installed: run `command -v agents-office-plugin`. If it prints nothing, do not run
anything else. Show the user this, as it is, and stop:

```text
agents-office: the agents-office package is not installed. Install it once, in a terminal:

    uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.3.0/agents_office-0.3.0-py3-none-any.whl"

(or: pipx install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.3.0/agents_office-0.3.0-py3-none-any.whl"). For a cloud-hosted office only:

    uv tool install "agents-office @ https://github.com/fredericowu/agents-office/releases/download/v0.3.0/agents_office-0.3.0-py3-none-any.whl"

(agents-office is not on PyPI yet, so these install the wheel from the GitHub Release.)

Then start a new Claude Code session and run /agents-office:office setup again.
```

Never run that install command yourself, and never run pip, pipx or uv for the user.

Rules:

- Run only `agents-office-plugin`, with the subcommand below. Show its output to the user as it is, without rewording numbers or paths.
- Never ask for, print or pass a cloud-hosted token. The token is set with `claude plugin configure agents-office` (the `cloud_token` option) and reaches the hooks only.

What to run:

- No arguments: `agents-office-plugin open`, then give the user the URL it prints. If it says setup has not run, offer `setup`.
- `setup`:
  1. Ask the user with AskUserQuestion: self-hosted (the office runs on this machine, on 127.0.0.1) or cloud-hosted (the hub is run by the service: URL and token).
  2. Ask for the office name. Default: `AW's Office`. At most 40 characters, no `<` or `>`.
  3. Self-hosted: run `agents-office-plugin setup --mode self-hosted --name '<name>' --open`. Put the name in single quotes and write any single quote inside it as `'\''`.
     Cloud-hosted: ask for the hub URL (https only) and the hub's public key (base64, from the hub operator), then run `agents-office-plugin setup --mode cloud-hosted --name '<name>' --cloud-url '<url>' --hub-key '<key>'`, and tell the user to set the token with `claude plugin configure agents-office`.
  4. Setup keeps the other target on: running it for cloud-hosted after self-hosted (or the reverse) makes every launch send to both. Self-hosted starts its hub when a session starts; add `--no-autostart` only if the user wants the hub used only when it is already running.
  5. Add `--dj` only if the user asks for the rooftop DJ (off by default). Add `--privacy metadata` only if the user asks for hashed project names.
- `disconnect`: ask which one (self-hosted or cloud-hosted), then run `agents-office-plugin disconnect self-hosted` or `agents-office-plugin disconnect cloud-hosted`. The other target keeps working.
- `status`, `pause`, `resume`, `doctor`, `clear`, `key rotate`: run `agents-office-plugin <the same words>`.
- Anything else: show the list above and stop.
