# agents-office

Watch your Claude Code sessions work, wait and leave in a small 3D office. Each session is a figure in a four-floor
tower: at a desk in the Lab while it works, on the Concierge floor when it is waiting for you, gone when it ends. The
office is watch-only: you look, you cannot type into it, and nothing in it can act on your sessions.

## Install

Two steps, once per machine. The plugin itself installs nothing; it calls the `agents-office` package, which you
install yourself.

1. Install the package (Python 3.11 or newer). Use `uv`, or `pipx` with the same argument:

   ```bash
   uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"
   ```

   For a cloud-hosted office only (no self-hosted hub), the plain package is enough: `uv tool install "agents-office @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"`.
   These install the wheel from the GitHub Release; the package is not on PyPI yet.

2. Install the plugin from the `/plugin` menu, or from this repository's own marketplace, then start a new Claude
   Code session:

   ```text
   /plugin marketplace add https://github.com/fredericowu/agents-office
   /plugin install agents-office@agents-office
   ```

Then run `/agents-office:office setup` and pick **self-hosted** or **cloud-hosted**.

Until the package is installed, the hooks do nothing and `/agents-office:office` only prints the install line above.
It never runs it for you.

## Self-hosted or cloud-hosted

- **Self-hosted**: the hub runs on your machine, on `127.0.0.1:9440`. Nothing leaves it. Default privacy level: `labels`.
- **Cloud-hosted**: the hub is run by the service, and your sessions report to it. Open the office's connect page, copy the
  command and run it in a terminal: `agents-office-plugin connect https://OFFICE.example.com <connect code>` (the code is
  single-use). The token is stored in a `0600` file and never printed; then start a session. Without a connect page, setup asks for
  the hub's `https://` URL and public key and the token is set with `claude plugin configure agents-office` (`cloud_token`).
  Default privacy level: `metadata`.

Step-by-step setup for each (cloud-hosted first, after the package and the plugin are installed), how to switch and how to verify:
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
Native Windows is not supported (WSL is).

`/agents-office:office disconnect self-hosted|cloud-hosted` stops sending to one of them.
The session-start hook is the only one that ever prints, and only that line. It makes no network call before Claude
continues; sending happens in a detached process.

## Commands

`/agents-office:office` prints the office address. Subcommands: `setup`, `login`, `status`, `disconnect`, `pause`, `resume`, `doctor`,
`clear` (end sessions whose figure is stuck) and `key rotate`. `doctor` names anything that is broken, including an
`agents-office-emit` that is not on the `PATH` your hooks see.

## What this plugin runs, sends and fetches

- **Runs.** Twelve hook events each run `hooks/emit`, a few lines of shell that call `agents-office-emit` when it is on
  `PATH` and otherwise do nothing. It never prints and always exits 0, so it never blocks or alters a session. The
  command runs `agents-office-plugin`.
- **Fetches.** Nothing. The plugin downloads and installs no code.
- **Sends.** One small sealed event per hook, only to the hub you configured. Each event carries a kind, a salted hash
  of the session id, a timestamp, a project label, the tool name, and for subagents their type. Prompts, tool input or
  output, errors, assistant text, the transcript path, the full working directory, notification text and the raw
  session id are never sent. No analytics, no tracking.

Every batch is sealed with X-Wing (X25519 plus ML-KEM-768) and ChaCha20-Poly1305 before it leaves the hook, when the Python cryptography library is installed (without it a self-hosted hub gets nothing, and a cloud-hosted office gets hashed metadata over https only if it accepts unsealed events; `doctor` shows how to turn sealing on); the hooks
hold only the hub's public key.

## More

Full guide, privacy policy and source: <https://github.com/fredericowu/agents-office>. Questions and bugs:
<https://github.com/fredericowu/agents-office/issues>. Licensed under Apache-2.0 (see `LICENSE`).
