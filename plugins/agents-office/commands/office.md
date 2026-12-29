---
description: Open, set up or check the agents-office view of your Claude sessions
argument-hint: "[setup|login [url] [--name N]|connect <url> <code>|status|disconnect|pause|resume|doctor|clear|key rotate]"
allowed-tools: Bash, AskUserQuestion
---

You run the agents-office plugin's command for the user. The command is `${CLAUDE_PLUGIN_ROOT}/hooks/office`, a launcher inside this
plugin (run it as `sh "${CLAUDE_PLUGIN_ROOT}/hooks/office"`, which works on Windows under Git Bash too) that runs the plugin's own bundled code with any Python 3.9 or newer. Nothing else needs to be installed for a cloud-hosted
office. This plugin never installs anything.

The user's arguments: `$ARGUMENTS`

Below, `office` stands for `sh "${CLAUDE_PLUGIN_ROOT}/hooks/office"`. If it prints that Python 3.9 or newer is needed, show that line to the
user as it is and stop: Linux has Python, macOS gets it with `xcode-select --install`. On Windows, install Python from python.org (and Git for Windows, which runs the hooks).

Two things need more than the plugin, and the plugin never runs their commands; `office doctor` prints them for the user's machine:

- Sealing the events (the Python `cryptography` library, in `~/.agents-office/venv`). Without it a cloud-hosted office that accepts
  unsealed events still works; a self-hosted office gets nothing.
- A self-hosted office (the hub runs on this machine) needs the agents-office package with its `[local]` extra. Only when the user
  chose self-hosted and `office` says the package is missing, show this, as it is, and stop:

```text
agents-office: a self-hosted office needs the agents-office package. Install it once, in a terminal:

    uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.2/agents_office-0.4.2-py3-none-any.whl"

(or: pipx install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.2/agents_office-0.4.2-py3-none-any.whl").
agents-office is not on PyPI yet, so this installs the wheel from the GitHub Release.

Then run /agents-office:office setup again.
```

Never run that install command yourself, and never run pip, pipx, uv or python -m venv for the user.

Rules:

- Run only `office`, with the subcommand below. Show its output to the user as it is, without rewording numbers or paths.
- Never ask for, print or pass a cloud-hosted token. It is stored by `connect` in a private file, or set with `claude plugin configure agents-office` (the `cloud_token` option); it reaches the hooks only.
- The user code that `login` prints (like `ABCD-EFGH`) is not a secret and may be shown. A device code never appears anywhere; never ask for or repeat a token.
- A connect code is single-use and goes only to `office connect`, and only when the user pasted that exact command or its two arguments (the address and the code). Never ask for a code, never put one in any other command, and never repeat it back.

What to run:

- No arguments: `office open`, then give the user the URL it prints. If it says setup has not run, offer `setup`.
- `setup`:
  1. Ask the user with AskUserQuestion: self-hosted (the office runs on this machine, on 127.0.0.1) or **Cloud-hosted (free or premium)** (the hub is run by the service: URL and token). Use exactly these two option labels: `Self-hosted` and `Cloud-hosted (free or premium)`.
  2. Ask for the office name. Default: `AW's Office`. At most 40 characters, no `<` or `>`.
  3. Self-hosted: run `office setup --mode self-hosted --name '<name>' --open`. Put the name in single quotes and write any single quote inside it as `'\''`.
     Cloud-hosted: run `login --name '<name>'` as below (the name goes in single quotes, a single quote inside it written `'\''`; the hosted office takes it after the approval and the output says so); that is the whole setup. If the user has a connect page instead, they can paste the command it shows (`connect <url> <code>`, with `office` in front of it here). Only without a connect page: ask for the hub URL (https only) and the hub's public key (base64, from the hub operator), then run `office setup --mode cloud-hosted --name '<name>' --cloud-url '<url>' --hub-key '<key>'`, and tell the user to set the token with `claude plugin configure agents-office`.
  4. Setup keeps the other target on: running it for cloud-hosted after self-hosted (or the reverse) makes every launch send to both. Self-hosted starts its hub when a session starts; add `--no-autostart` only if the user wants the hub used only when it is already running.
  5. Add `--dj` only if the user asks for the rooftop DJ (off by default). Add `--privacy metadata` only if the user asks for hashed project names.
- `login [url] [--name N]`: run `office login` (add `'<url>'` only when the user gave an `https://` address, and `--name '<name>'` only when the user gave an office name; it is sent to a personal hosted office once approved). The default address is https://office.aw.tekflox.com (the `cloud_url` plugin option overrides it). It prints an address and a short user code, tries to open a browser and waits up to 10 minutes for the user to approve it: show its output as it is, and tell the user to approve only if they just started this. Add `--no-browser` over SSH or when the user asks. Run it with the Bash timeout set to 600000 ms, because it waits for the approval. Never run it twice in a row: each run starts a new login.
- `connect <url> <code>`: only when the user's arguments are exactly an `https://` address and a connect code, run `office connect '<url>' '<code>'` (single quotes) and show its output as it is. If the arguments are missing or look otherwise, do not run anything: tell the user to open the office's connect page and paste the command it shows.
- `disconnect`: ask which one (self-hosted or cloud-hosted), then run `office disconnect self-hosted` or `office disconnect cloud-hosted`. The other target keeps working.
- `status`, `pause`, `resume`, `doctor`, `clear`, `key rotate`: run `office <the same words>`.
- Anything else: show the list above and stop.
