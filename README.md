# agents-office

A small, watch-only 3D office for your AI agents. Each Claude Code session is a figure in a four-floor tower: at a desk
in the Lab while it works, on the Concierge floor when it is waiting for you, gone when it ends. You look; you cannot
type into it, and nothing in it can act on your sessions.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/img/tower.png">
  <img src="docs/img/demo.gif" alt="A 16-second loop of the synthetic demo office: invented sessions start work at their desks, one is blocked waiting for a human and is then answered, a subagent joins, and one session finishes" width="800">
</picture>

![The office tower with six synthetic sessions: two blocked, four working or done](docs/img/tower.png)

This repository holds the engine (hub, reducer, world document and validator, sealed ingest, the bundled browser
frontend) and a Claude Code plugin that feeds it. Licensed under Apache-2.0.

## Contents

- [What you see](#what-you-see)
- [Run the self-hosted office](#run-the-self-hosted-office)
- [Install the Claude Code plugin](#install-the-claude-code-plugin)
- [Other coding CLIs](#other-coding-clis)
- [Use cases and reviewer quick-start](#use-cases-and-reviewer-quick-start)
- [What the plugin runs, sends and fetches](#what-the-plugin-runs-sends-and-fetches)
- [Privacy: what is sent](#privacy-what-is-sent)
- [Support](#support)
- [Encryption and the threat model](#encryption-and-the-threat-model)
- [Security of the self-hosted server](#security-of-the-self-hosted-server)
- [Screenshots](#screenshots)

## What you see

The default world has one building with four floors:

| Floor | Name | What happens there |
|---|---|---|
| `RF` | Rooftop Lounge | The roof: pool, lounge, and the optional DJ booth. |
| `LAB` | Lab | The office floor where sessions that are working sit at desks. |
| `C` | Concierge | Sessions that are waiting on you go here. |
| `L` | Lobby | The ground floor. |

**BLOCKED and the Concierge.** When Claude asks you something (a permission prompt, or a question), that session is
painted `BLOCKED` and its figure walks to the Concierge floor, where it waits until you answer. The header counts blocked
sessions and the heat gauge rises. A rule in the world document does the placement (`Waiting sessions go to the
Concierge`); it is data, not code.

![Two blocked sessions waiting on the Concierge floor](docs/img/floor-concierge.png)

![Sessions working at desks in the Lab, one finished, two subagents](docs/img/floor-lab.png)

**Subagents** appear as figures of their own next to their parent, named by agent type at the default privacy level.

**The rooftop DJ** (a booth and an "AGENTS FM" radio chip) is **off by default**. It is a flag: while it is off, no DJ
route exists and the DJ script is never loaded. Turn it on with `--dj` (below).

![The rooftop lounge](docs/img/floor-rooftop.png)

Controls: `DIRECTOR` (auto camera), `FREE`, `FLY` and `WALK`; the floor rail on the left; `?` lists every key.

## Run the self-hosted office

You need Python 3.11 or newer.

```bash
git clone https://github.com/fredericowu/agents-office
cd agents-office
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[local]"

agents-office hub serve
```

It prints `serving AW's Office on http://127.0.0.1:9440`. Open that address in a browser. A new office is empty and says
"waiting for activity" until a session reports in (next section, or the synthetic demo under [Screenshots](#screenshots)).

Options go before `serve`:

```bash
agents-office hub --port 9500 --name "My Office" --dj serve
```

| Option | Default | Meaning |
|---|---|---|
| `--data-dir` | `$AGENTS_OFFICE_HOME`, else `~/.agents-office` | Where keys and the ingest token live. |
| `--port` | `9440` | Loopback port. The host is always `127.0.0.1`. |
| `--name` | `AW's Office` | The sign, header and tab title (1 to 40 characters). |
| `--dj` | off | Turn the rooftop DJ on. |

Other commands: `agents-office hub status [--json]` (running or not, which keys exist; it never prints the token),
`hub key rotate` and `hub clear --yes`. On first start the hub creates its sealing key and an ingest token under the
data directory (mode `0600`).

## Install the Claude Code plugin

The plugin's hooks send one small event per hook to an office hub, sealed when the Python `cryptography` library is available.
Requirements: Claude Code 2.1.275 or later, and Python 3.9 or newer on the machine.

**Cloud-hosted: the plugin install is enough.** The plugin ships its own copy of the code it runs (standard library only), so
there is no package to install:

```bash
claude plugin marketplace add https://github.com/fredericowu/agents-office
claude plugin install agents-office@agents-office
```

Start Claude Code and approve the browser tab that opens once (see Auto-connect). `/agents-office:office login` does the same
from a session. That is the whole setup.

What is still needed on a machine, and nothing else:

- **Python 3.9 or newer.** Linux has it. macOS has it after the Command Line Tools (`xcode-select --install`). On native Windows install it from python.org and also
  Git for Windows (the launcher is a POSIX shell script that Claude Code runs under Git Bash). Without a Python the plugin sends nothing and
  says so once a day at session start.
- **The `cryptography` library, only to seal events.** Run `/agents-office:office doctor`: it prints the two commands for your
  system (create `~/.agents-office/venv`, then `pip install "cryptography>=47,<49"` into it). The plugin never runs them. After
  that the next hook sends sealed batches, with no other change. Without the library a cloud-hosted office that says it accepts
  unsealed events still works (hashed project names, https only); a self-hosted hub gets nothing.
- **The `agents-office` package with the `[local]` extra, only for a self-hosted hub** (the hub runs on your machine). Install it
  once with `uv` or `pipx` ([how to install uv](https://docs.astral.sh/uv/getting-started/installation/)):

  ```bash
  uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.3/agents_office-0.4.3-py3-none-any.whl"
  ```

  This installs the wheel attached to the GitHub Release; the package is not on PyPI. The plugin always runs its own bundled
  copy, so the package only supplies the hub (and its `agents-office-plugin` command for the self-hosted setup).

Self-hosted setup: `/agents-office:office setup` in a session asks **Self-hosted** or **Cloud-hosted (free or premium)** and the office name; the
terminal form is `agents-office-plugin setup --mode self-hosted --name 'My Office'`.
To try a checkout without installing the plugin: `claude --plugin-dir /path/to/agents-office/plugins/agents-office`.

### Choose self-hosted or cloud-hosted

- **Cloud-hosted**: the hub is run by the service; your sessions report to it with an `https://` URL and a token. Default
  privacy level: `metadata`.
- **Self-hosted**: the hub runs on your machine, on `127.0.0.1:9440`. Nothing leaves it. Default privacy level: `labels`.

Cloud-hosted starts right after the plugin install; self-hosted also needs the package (see above).

**Cloud-hosted, step by step**

1. Start Claude Code. On the first launch of a machine with no setup, a browser tab opens on the hosted office with a short code;
   approve it once, only if you just started Claude Code on this machine. That is the whole setup: one plugin
   install, then no configuration. No browser (SSH, a container)? Run `/agents-office:office login` or
   `/agents-office:office login --no-browser`, which prints the address and the code to approve on any device.
2. Another office, or a machine you cannot approve on: `/agents-office:office login https://OFFICE.example.com`. As a fallback, the
   office's connect page shows a command to paste: `/agents-office:office connect https://OFFICE.example.com <connect code>`
   (the code is single-use and valid for 10 minutes). Either way a token is stored in `~/.agents-office/cloud_token`
   (mode `0600`), never printed and never written to the config file. Plain `http` is refused so a code or token never crosses it.

   **Naming the office.** `login --name 'Mac Mini'` (and `connect ... --name`, and `setup` with a stored token) also tells a personal hosted office the name,
   so its page shows it; without `--name` the office keeps its own name ("Your Office"). A shared workspace office keeps the name its owner set: the
   plugin says so, and the name stays on this machine only. The hosted service must support it (it answers 404/405 otherwise, and the plugin says that too).
3. Open the office's own address in a browser.

**Self-hosted, step by step**

1. Install the package with the `[local]` extra at step 1 above.
2. From a terminal, before you start Claude Code: `agents-office-plugin setup --mode self-hosted --name 'My Office' [--port 9440] [--dj] [--privacy metadata]`
   (default name `AW's Office`). Setup creates the sealing key and the ingest token, starts the hub and prints
   `open    http://127.0.0.1:9440`. With a config in place the first-launch cloud login is not offered. Inside Claude Code the
   same is `/agents-office:office setup`, then choose **self-hosted**.
3. Start a new Claude Code session.
4. To run the server by hand: `agents-office hub serve`. The next hook restarts the hub if it stopped.
5. Open `http://127.0.0.1:9440` in a browser.

A self-hosted hub on native Windows is not supported (use WSL).

**Switch between them.** Re-run `/agents-office:office setup` and choose the other one (name and privacy are kept).
Cloud-hosted needs the token (step 4); self-hosted needs the `[local]` extra
(`uv tool install --force "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.3/agents_office-0.4.3-py3-none-any.whl"`). History is not moved between hubs.

**Verify.** `/agents-office:office status` shows the mode (`local` for self-hosted, `cloud` for cloud-hosted), the hub
address and token and key presence. `/agents-office:office doctor` prints one line per check and every line should say
`ok`. Then open the office address and start a session: its figure appears.

### Auto-connect

After setup there is nothing to connect: every Claude Code launch sends to each target you set up. The session-start hook
returns at once and a detached process does the sending, so a launch is never slowed and never blocked.

- **Both at once.** Setup keeps the other target on. After self-hosted and then cloud-hosted setup, one hook gives one
  sealed batch to each: project labels to your machine, hashed metadata to the cloud-hosted office. Each target has its own
  spool and drainer; one being down never affects the other. Stop one with
  `agents-office-plugin disconnect self-hosted` or `agents-office-plugin disconnect cloud-hosted`.
- **Self-hosted hub.** By default the hub starts when a session starts and it is not running, and the next hook delivers
  what was kept. Choose `agents-office-plugin setup --mode self-hosted --no-autostart` to use the hub only when it already
  answers on `127.0.0.1`: with it down nothing is kept and no process is started, and the next hook after you start it
  delivers.
- **Cloud-hosted.** Needs its URL, public key and ingest token once (`agents-office-plugin connect`, or `claude plugin configure agents-office`, or a `0600`
  file `~/.agents-office/cloud_token` holding only the token). When the hub is down, batches are kept (sealed) and sent
  later.
- **A refused token.** On a 401 or 403 the token is not retried more than every 5 minutes. The next session start shows one
  line naming the hub's address (the origin of your configured URL, never the token), at most once per 24 h; no other hook
  prints anything. `/agents-office:office status` and `doctor` show the same at any time. Set a new token to fix it.
- **Hosted office.** The addresses are https://office.aw.tekflox.com and https://agents-office.aw.tekflox.com.
- **First launch (device login).** With no config on the machine, the first Claude Code launch contacts the default office,
  https://office.aw.tekflox.com, once: the hook returns at once and a detached process asks the office for a login code, opens one browser tab
  on the office's own address and waits up to 10 minutes for you to approve it (approve only if you just started Claude Code
  here). If a self-hosted hub already answers on `127.0.0.1` with its files in the data folder, that hub is used instead and the
  cloud is not contacted. It happens once per machine: if you do not approve, a later launch prints one line (at most once a
  day) pointing at `/agents-office:office login`, and nothing opens again. A plugin option `cloud_url` replaces the default
  address; plugin option `mode` set to `off` or `local` turns the first-launch login off. An existing config is never touched.

### Everyday commands

`/agents-office:office` with no argument prints the address; subcommands are `setup`, `login`, `status`, `pause`, `resume`,
`doctor`, `clear` (end sessions whose figure is stuck), `disconnect`, `key rotate`, and `clis` with `<cli> install|uninstall|status`
for the other coding CLIs (see [Other coding CLIs](#other-coding-clis)).

When the hub is down, events are kept in `~/.agents-office/spool/` (sealed: the hooks can write but not read it) and
sent when it answers again. Hooks never print (one line at session start when a cloud token was refused, see Auto-connect) and never fail a session; the terminal ones (`Stop`, `SessionEnd`) return in
well under 150 ms because a detached child does the sending.

Troubleshooting: `/agents-office:office doctor` names what is broken: the Python the launcher chose, whether sealing is on (and the
two commands to turn it on), the config, the hub. The hub log is `~/.agents-office/run/hub.log`. Upgrade the plugin with
`claude plugin update agents-office@agents-office`, and a self-hosted package with `uv tool upgrade agents-office`.
`~/.agents-office/venv` is the optional sealing venv (it holds only `cryptography`); the launcher uses its Python when it exists,
or the one named by `AGENTS_OFFICE_PYTHON`. After changing the office name, stop the hub
(`pkill -f "agents_office hub"`) and run any command again to restart it.

## Other coding CLIs

The office shows sessions from four coding CLIs, each through its own adapter in `agents_office/adapters/` (one module per
CLI, registered in `agents_office/adapters/__init__.py`). Every adapter goes through the same emitter, privacy rules,
sealing, spool and hub as Claude Code; it only translates its CLI's hooks, wires them and declares what its CLI cannot
report. A session of a CLI other than Claude Code gets its own figure, `cc:<cli>.<project>`, next to a Claude Code session in
the same folder, and the inspect panel names the CLI. Run `setup` first: before it, the hooks of every CLI send nothing.

Below, `office` is `/agents-office:office` inside Claude Code, or `sh "<plugin folder>/hooks/office"` in a shell. Each CLI
other than Claude Code has the same three commands (`--config-dir DIR` points at a config folder other than the CLI's
default):

```text
office <cli> install     wire the CLI's hooks to the stable copy in ~/.agents-office/bundle
office <cli> uninstall   remove only what install wrote; the copy goes when no CLI uses it any more
office <cli> status      which hooks are wired, and what the office will not show for this CLI
```

`office clis` (`--json` for a machine-readable list) reads, and changes nothing: for every registered CLI it shows whether its
command is on `PATH`, whether its hooks are wired in its default config folder, its capability flags and what the office will
not show for it. For Claude Code, `wired` only says whether the copy you ran carries the plugin's hook manifest; it cannot
tell whether the plugin is installed and enabled in Claude Code (`claude plugin list` shows that).

`install` copies the plugin's own launchers and bundled code to `~/.agents-office/bundle` and points the CLI there, because
Claude Code deletes a plugin's folder on every update; the copy is refreshed the next time `office` runs after a plugin update.

### Claude Code

Wired by the plugin itself (its `hooks/hooks.json`), so there is nothing to install, uninstall or point at: `office claude
install` says so, and `office claude status` lists the hooks the plugin wires. Claude Code reports everything the office shows.

### Antigravity CLI

`office antigravity install` adds a named `agents-office` entry to `~/.gemini/config/hooks.json` (the file `agy`'s `/hooks`
command writes). Your other named hooks are kept; `antigravity uninstall` removes only that entry, and `antigravity status`
lists what is wired and says when the entry is disabled in `/hooks`. The prompt, tool arguments, tool output and errors in an
Antigravity payload are never read.

Not shown: Antigravity has no hook for a session end, a permission prompt or a subagent, so the office shows no session end, no
waiting state and no subagents for it. A figure leaves when the hub times the session out, or on `office clear`.

### OpenCode

OpenCode has no command hooks. `office opencode install` writes one plugin file, `plugins/agents-office.js`, into OpenCode's
config folder (`$OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode` or `~/.config/opencode`); OpenCode loads it on its
next start. The file passes only ids, the session's folder, tool names and a timestamp. `opencode uninstall` removes it (only a
file that carries its marker line), and `opencode status` says whether it is there and which launcher it runs.

Not shown: the session end is sent only on a clean exit. An OpenCode server or TUI killed by a signal sends none, and its figure
stays until the hub times the session out, or `office clear`.

### Codex CLI

`office codex install` adds hooks to `$CODEX_HOME/hooks.json` (default `~/.codex`), keeping any hooks already there; `codex
uninstall` removes only ours and `codex status` lists what is wired. The hooks print nothing, because Codex reads a hook's
output as a decision.

Codex asks you to review new hooks before it runs them, and agents-office never writes that approval for you: after `install`,
approve the agents-office hooks once in Codex, or they run nothing. Not shown: a Codex tool failure or turn failure, and a
refused Codex prompt clears only on the next prompt.

## Use cases and reviewer quick-start

Typical uses:

1. **Run several sessions and see who needs you.** Each session is a figure; a blocked one walks to the Concierge
   floor and the header counts it, so you notice a permission prompt without tabbing through terminals.
2. **Leave long jobs running on a second screen.** Working sessions sit at desks in the Lab and go quiet when they stop.
3. **Watch subagents fan out.** Subagents appear next to their parent, named by type at the `labels` level.
4. **Share a team view.** Point several machines at one cloud-hosted office; only sealed, metadata-level events
   leave each machine.
5. **Check what is shared.** Switch to `privacy: metadata` to hash project names before anything is sent.

Reviewer quick-start (no account, no Claude session needed): the synthetic demo office replays invented sessions
(`orchard-api`, `compass-cli` and so on) through the real emitter into a throwaway self-hosted hub.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[local]" playwright pillow
python -m playwright install chromium
python scripts/screenshots.py          # writes docs/img/*.png from the demo office
```

To look at it in a browser instead, run `agents-office hub serve` (see [Run the self-hosted office](#run-the-self-hosted-office)),
open `http://127.0.0.1:9440` and feed it the same synthetic payloads with `python -m agents_office.emitter <Hook>`.

## What the plugin runs, sends and fetches

**Runs.** Twelve hook events (session start and end, prompts, tool use, subagents, notifications and permission
requests) each run `hooks/emit`, a short POSIX shell launcher that finds a Python 3.9 or newer and runs the plugin's own
bundled copy of the emitter (`plugins/agents-office/lib`, standard library only, generated from `agents_office/` by
`scripts/sync_plugin_lib.py` and checked byte for byte in CI). The Python it picked is cached in `~/.agents-office/run/python`.
It always exits 0, never prints (one line at session start is the exception) and never blocks a session. `/agents-office:office`
runs the same bundled code through `hooks/office`. A self-hosted hub is started by the installed package's `agents-office` command.

**Fetches.** Nothing. The plugin folder (`plugins/agents-office/`) downloads and installs no code and runs no `pip`, `uv` or
`venv` command; it prints commands for you to run.

**Copies.** Only for another coding CLI (`office <cli> install`): the plugin copies its two launchers, `lib/` and `LICENSE` to
`~/.agents-office/bundle` (`$AGENTS_OFFICE_HOME/bundle`) and wires that CLI to `bundle/hooks/office`, so a Claude plugin update,
which deletes the old version's folder, does not leave the other CLI running a script that is gone. Any later office command run
from an updated plugin refreshes the copy (a hook never does); `office <cli> status` names a missing or out-of-date copy, and the
last `office <cli> uninstall` deletes it. See `agents_office/bundle.py`. The hub's frontend is bundled in the package and loads no remote scripts.

**Sends.** Only the sealed, privacy-minimal events described in [Privacy: what is sent](#privacy-what-is-sent), and only
to the hub you configured: `127.0.0.1` when self-hosted, your `https://` URL when cloud-hosted. No analytics, no
tracking, no other destination. See `PRIVACY.md`.

## Privacy: what is sent

Each event carries only: a kind (prompt, tool start, stop, and so on), a salted hash of the session id, a timestamp, a
project label, the tool name, for subagents their type, and for a CLI other than Claude Code the CLI's name (`codex`, for
example; a Claude Code event names none).

**Never sent, at any privacy level:** prompts, tool input or output, errors, assistant text, the transcript path, the full
working directory, notification text, and the raw session id.

| Level | Project | Subagent type | MCP tool names |
|---|---|---|---|
| `labels` (self-hosted default) | folder name | real type | as is |
| `metadata` (cloud-hosted default) | salted hash | `subagent` | collapsed to `mcp` |

You can also alias or exclude projects in `~/.agents-office/config.json`.

Full policy: [`PRIVACY.md`](PRIVACY.md).

## Encryption and the threat model

When the Python `cryptography` library is available to the launcher's Python (see the optional sealing venv above), every batch of events is sealed before it leaves the hook: one X-Wing encapsulation (X25519 plus ML-KEM-768, a hybrid
post-quantum KEM) per batch, then ChaCha20-Poly1305 over the payload, with the header as authenticated data. The
hooks hold only the hub's **public** key. The format is in `agents_office/seal/envelope.py`; golden and X-Wing test
vectors are in `tests/fixtures/`.

What that buys you, and what it does not:

- **Protects** events in transit to a cloud-hosted hub (beyond TLS), and events waiting in the spool: a process or backup that
  reads `~/.agents-office/spool/` sees ciphertext, because the hooks cannot decrypt what they wrote.
- **Detects** tampering, reordering and replay of a batch.
- **Without the library, sealing is off.** `doctor` says so and prints the command that turns it on. A self-hosted target then
  sends nothing, because a local hub cannot run without the library. A cloud-hosted target sends nothing either, unless the
  office says it accepts unsealed events (`"plain": true` in its key answer, saved as `cloud.plain`; no office does today). Only
  then are events posted as JSON over `https://`, at privacy `metadata` whatever you configured (hashed project names, no real
  subagent types), never written to the spool, and dropped if the send fails. What is lost is the protection beyond TLS and the
  ciphertext spool; prompts, tool input and output and paths are never in an event either way. One line at session start,
  at most once a day, tells you.
- **Does not protect against the hub's operator.** Whoever runs the hub holds the private key and sees the events. That
  is why the events are privacy-minimal to begin with, and why the cloud-hosted default hashes project names.
- **Does not protect against a compromised machine.** Anything running as your user can read the ingest token and the
  hub's key (a `0600` file, or the OS keychain where available), or watch the screen.
- **Hides content you never send, not metadata you do.** The hub learns that a session exists, when it is active, in
  which labelled project, and which tool it used.
- There is no key escrow: a lost key means batches sealed to it are unreadable. A rotated key stays valid for 24 hours so
  in-flight and spooled batches still open.

## Security of the self-hosted server

The self-hosted hub is built to be safe to leave running:

- It binds `127.0.0.1` only; there is no host option.
- A request whose `Host` header is not its own address gets `421` (DNS rebinding: a web page on another name cannot
  read your office).
- A write needs an `Origin` equal to the `Host`; the WebSocket upgrade too. The event endpoint is the opposite: a
  request that carries an `Origin` is refused, so a browser never posts events.
- There is no CORS: no `Access-Control-*` header is ever sent and `OPTIONS` is `405`.
- Every response carries a strict Content-Security-Policy.
- The route list is fixed; anything not on it does not exist.
- Approvals are off: permission requests are dropped on ingest, so the page never shows a question it cannot answer.
- Ingest needs the bearer token, and the batch must open under the hub's key.

## Screenshots

The images above come from the real local server, not a mock-up, fed by invented sessions (`orchard-api`,
`compass-cli` and so on) in a throwaway data directory. Regenerate them:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[local]" playwright pillow
python -m playwright install chromium
python scripts/screenshots.py          # writes docs/img/*.png
python scripts/record_demo.py          # writes docs/img/demo.mp4, demo.webm, demo.gif and demo-poster.png (needs an ffmpeg with libx264 and libvpx-vp9 on PATH or FFMPEG=...)
```

The script starts the hub on a free loopback port, replays synthetic hook payloads through the real emitter, captures
the page, and re-saves each PNG with no metadata. The same recipe is a handy way to see the office without a Claude
session.

## Developing

```bash
pip install -e ".[test]"
pytest
```

## Install and release

See `docs/INSTALL.md` (the step-by-step install guide) and `docs/RELEASING.md` (tag-driven release, owner checklist).

## Layout

- `plugins/agents-office/` is the Claude Code plugin: manifest, hooks, the `hooks/emit` shim, the command, its
  listing README, licence and icon. `.claude-plugin/marketplace.json` at the root points at it.
- `agents_office/` is the package. Modules are imported by path (`agents_office.hub`, `.world`,
  `.static`, `.scope`, `.seal`); the package root re-exports nothing, so importing `seal` never pulls in the hub.
- `agents_office/testing/` is the contract suite a consumer runs against its own `Source`, ingest auth and seed.
- `tests/` holds the engine's own tests, including the seal golden vectors and the X-Wing vectors.

## CI

`.github/workflows/test.yml` runs the suite on four GitHub-hosted platforms: `ubuntu-24.04` (Linux x64),
`ubuntu-24.04-arm` (Linux arm64), `macos-15` (macOS arm64) and `macos-15-intel` (macOS x64). Each leg asserts the
platform it ran on and installs with `--only-binary=:all:`, so a missing wheel fails instead of compiling.

`.github/workflows/security-scan.yml` (gitleaks and trufflehog over the history, plus the denylist in
`.gitleaks.toml`) and `.github/workflows/commitlint.yml` (Conventional Commits) gate every pull request. Run the
scan locally with `scripts/scan.sh`. See `CONTRIBUTING.md` and `docs/release-checklist.md`.
`.github/workflows/code-review.yml` runs one automated review of each same-repository pull request and
squash-merges it once CI is green. To report a vulnerability, see `SECURITY.md`.

## Support

Questions, bugs and feature requests: [GitHub Issues](https://github.com/fredericowu/agents-office/issues), or
info@tekflox.com for privacy and support questions. For a
security problem use private vulnerability reporting instead (see `SECURITY.md`).
