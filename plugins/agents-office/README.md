# agents-office

Watch your Claude Code sessions work, wait and leave in a small 3D office. Each session is a figure in a four-floor
tower: at a desk in the Lab while it works, on the Concierge floor when it is waiting for you, gone when it ends. The
office is watch-only: you look, you cannot type into it, and nothing in it can act on your sessions.

## Install

For a cloud-hosted office the plugin install is enough. The plugin ships its own copy of the code it runs (standard library
only), so there is no package to install. Install it from the `/plugin` menu, or from this repository's own marketplace, then start a
new Claude Code session:

```text
/plugin marketplace add https://github.com/fredericowu/agents-office
/plugin install agents-office@agents-office
```

Start Claude Code and approve the browser tab that opens once; or run `/agents-office:office setup` and pick **self-hosted** or
**cloud-hosted**.

What is still needed on the machine:

- **Python 3.9 or newer.** Linux has it; macOS has it after `xcode-select --install`. On native Windows install it from python.org, and Git for Windows too (the hooks run under Git Bash).
  Without it the plugin sends nothing and says so once a day at session start.
- **The `cryptography` library, only to seal events.** `/agents-office:office doctor` prints the two commands for your system
  (a venv at `~/.agents-office/venv` holding `cryptography`). The plugin never runs them. Without the library a cloud-hosted
  office that accepts unsealed events still works (hashed project names, https only); a self-hosted hub gets nothing.
- **The `agents-office` package with `[local]`, only for a self-hosted hub.** Install it once, following [docs/INSTALL.md](https://github.com/fredericowu/agents-office/blob/master/docs/INSTALL.md).

## Self-hosted or cloud-hosted

- **Self-hosted**: the hub runs on your machine, on `127.0.0.1:9440`. Nothing leaves it. Default privacy level: `labels`.
- **Cloud-hosted**: the hub is run by the service, and your sessions report to it. Open the office's connect page, copy the
  command and run it as `/agents-office:office connect https://OFFICE.example.com <connect code>` (the code is
  single-use). The token is stored in a `0600` file and never printed; then start a session. Without a connect page, setup asks for
  the hub's `https://` URL and public key and the token is set with `claude plugin configure agents-office` (`cloud_token`).
  Default privacy level: `metadata`.

Step-by-step setup for each (cloud-hosted first, right after the plugin is installed), how to switch and how to verify:
<https://github.com/fredericowu/agents-office/blob/master/docs/INSTALL.md#choose-self-hosted-or-cloud-hosted>.

## Auto-connect

There is no connect step: every Claude Code launch sends to each target you set up, with no command after setup.
Setup keeps the other target on, so a launch can send to both. Each target has its own privacy level, sealed batch and
spool. One being down never affects the other.

- **Self-hosted** starts its hub when a session starts and it is not running (turn off with
  `agents-office-plugin setup --mode self-hosted --no-autostart`: the hub is then used only when it is already up, and
  nothing is kept for it while it is not).
- **Cloud-hosted** needs its URL, public key and token once (`connect` sets all three). If the hub refuses the token, the next session start shows
  one line (at most once per 24 h) naming the hub's address; `/agents-office:office status` shows it at any time.

With no config at all, the first launch offers a one-time device login to the default office, https://office.aw.tekflox.com (the
`cloud_url` plugin option replaces it; `mode` set to `off` or `local` turns it off): one browser tab, approve it once. The
hook makes no network call before Claude continues; a detached process does the login. If it is not approved, one line a day
points at `/agents-office:office login`. Without a browser: `/agents-office:office login` prints the address and a code.
On native Windows this works the same way (Python and Git for Windows needed). Known limits on native Windows: it is tested on a GitHub-hosted Windows runner (the emitter, the login child, the file locks, the ACL and the launcher under Git Bash), not yet in a real Claude Code session on Windows. If Claude Code runs hooks inside a job object that ends the detached child when the hook process exits, the send of a Stop or SessionStart event could be cut short; that is unverified. Without Git for Windows Claude Code would run the hook in PowerShell, which has no `sh`: the plugin does not support that.

`/agents-office:office disconnect self-hosted|cloud-hosted` stops sending to one of them.
The session-start hook is the only one that ever prints, and only that line. It makes no network call before Claude
continues; sending happens in a detached process.

## Commands

`/agents-office:office` prints the office address. Subcommands: `setup`, `login`, `status`, `disconnect`, `pause`, `resume`, `doctor`,
`clear` (end sessions whose figure is stuck), `key rotate`, and `clis` with `<cli> install|uninstall|status` for the
other coding CLIs below. `doctor` names anything that is broken, including which Python
the launcher chose and the two commands that turn sealing on.

## Other coding CLIs

The same plugin folder also sends sessions from other coding CLIs to the office, each as its own figure
(`cc:<cli>.<project>`), with the same privacy rules, sealing and hub. Run `setup` first. Below, `office` is
`/agents-office:office`, or `sh "<plugin folder>/hooks/office"` in a shell; `--config-dir DIR` points at a config folder
other than the CLI's default.

- `office clis` lists every CLI the office can show: its command on `PATH` or not, wired or not, its capability flags and what
  the office will not show for it (`--json` for a machine-readable list). It changes nothing. For Claude Code, `wired` only
  says whether this copy carries the plugin's hook manifest, not whether the plugin is enabled (`claude plugin list`).
- `office <cli> install` wires the CLI to the stable copy described below, `office <cli> uninstall` removes only what install
  wrote, and `office <cli> status` lists what is wired and what the office will not show.

### Claude Code

This plugin wires its own hooks: nothing to install. Claude Code reports everything the office shows.

### Antigravity CLI

`office antigravity install` adds a named `agents-office` entry to `~/.gemini/config/hooks.json` (the file `agy`'s `/hooks`
command writes), keeping your other named hooks; `uninstall` removes only that entry. Not shown: Antigravity has no hook for a
session end, a permission prompt or a subagent, so there is no session end, no waiting state and no subagents for it.

### OpenCode

`office opencode install` writes one plugin file, `plugins/agents-office.js`, into OpenCode's config folder (default
`$OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode` or `~/.config/opencode`); OpenCode loads it on its next start, and
`uninstall` removes it (only a file that carries its marker line). The file passes only ids, the session's folder, tool names
and a timestamp. Not shown: the session end is sent only on a clean exit; an OpenCode killed by a signal sends none.

### Codex CLI

`office codex install` adds hooks to `$CODEX_HOME/hooks.json` (default `~/.codex`), keeping any hooks already there;
`uninstall` removes only ours. Codex asks you to review new hooks before it runs them: approve the agents-office hooks once
in Codex, the plugin never does it for you. Not shown: a Codex tool or turn failure, and a refused Codex prompt clears only on
the next prompt.

## What this plugin runs, sends and fetches

- **Runs.** Twelve hook events each run `hooks/emit`, a short shell launcher that finds a Python 3.9 or newer and runs the
  plugin's own bundled copy of the emitter (`lib/`, standard library only). It never prints (one line at session start is the
  exception) and always exits 0, so it never blocks or alters a session. The command runs the same code through `hooks/office`.
- **Fetches.** Nothing. The plugin downloads and installs no code and runs no `pip`, `uv` or `venv` command; it only prints
  commands for you to run.
- **Copies.** Only when you wire another coding CLI to the office (`office <cli> install`): the plugin copies its own two
  launchers, its bundled code (`lib/`) and its `LICENSE` to `~/.agents-office/bundle` and points that CLI there, because Claude
  Code deletes a plugin's folder on every update. The copy is the same files, refreshed the next time `/agents-office:office`
  runs after a plugin update, and deleted when the last such CLI is uninstalled (`office <cli> uninstall`). Claude Code's own
  hooks never use it.
- **Hosts.** The plugin talks only to `https://office.aw.tekflox.com` and `https://agents-office.aw.tekflox.com` (the default hosted office) and to
  `127.0.0.1` and `localhost` (a self-hosted hub). An address you set yourself with the `cloud_url` option, or a self-hosted hub on
  another machine, is your own choice and is not on that list.
- **Sends.** One small sealed event per hook, only to the hub you configured. Each event carries a kind, a salted hash
  of the session id, a timestamp, a project label, the tool name, and for subagents their type. Prompts, tool input or
  output, errors, assistant text, the transcript path, the full working directory, notification text and the raw
  session id are never sent. No analytics, no tracking.

Every batch is sealed with X-Wing (X25519 plus ML-KEM-768) and ChaCha20-Poly1305 before it leaves the hook, when the Python cryptography library is available to the launcher's Python (without it a self-hosted hub gets nothing, and a cloud-hosted office gets hashed metadata over https only if it accepts unsealed events; `doctor` shows how to turn sealing on); the hooks
hold only the hub's public key.

## More

Full guide, privacy policy and source: <https://github.com/fredericowu/agents-office>. Questions and bugs:
<https://github.com/fredericowu/agents-office/issues>. Privacy and support contact: info@tekflox.com. Licensed under Apache-2.0 (see `LICENSE`).
