# Install

This guide takes a clean machine to a running office. Pick one path:

- **Cloud-hosted**: the hub is run by the service (or by someone for you), and your sessions report to it. Nothing to run yourself.
- **Self-hosted**: the hub runs on your machine, on `127.0.0.1`. Nothing leaves it.

Either way you do the same four things in this order: install the package ([1](#1-install-the-package)), install the plugin ([2](#2-install-the-plugin)), choose a mode ([Choose self-hosted or cloud-hosted](#choose-self-hosted-or-cloud-hosted), then [3. Set up](#3-set-up)), and switch or verify.
The plugin itself installs nothing: its hooks and its command call two commands of the package, `agents-office-emit` and
`agents-office-plugin`.

## Requirements

- Claude Code 2.1.275 or later.
- macOS or Linux.
- Python 3.11 or newer, and [`uv`](https://docs.astral.sh/uv/getting-started/installation/) or `pipx` to install the package.
- Network access to PyPI (or GitHub) for the one package install. The plugin itself fetches nothing.

## Choose self-hosted or cloud-hosted

|  | Cloud-hosted | Self-hosted |
|---|---|---|
| Where the hub runs | The service, behind an `https://` URL | Your machine, `127.0.0.1:9440` |
| What you need | The plain package; a browser approval once | The package with the `[local]` extra |
| Where events go | To that hub only, sealed when the cryptography library is installed | Never off your machine |
| Default privacy level | `metadata` | `labels` |

The step-by-step for each is in [3. Set up](#3-set-up), after the package and the plugin are installed.

## 1. Install the package

In a terminal, once per machine:

```bash
uv tool install "agents-office @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"            # cloud-hosted: the hub runs elsewhere, smaller install
uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"   # self-hosted: the hub runs on this machine and needs the [local] extra
```

`pipx install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"` works the same way.

These commands install the wheel attached to the GitHub Release. The package is not on PyPI yet; once it is, the short
forms `uv tool install "agents-office[local]"` and `uv tool install agents-office` will work too.

Each release also carries a `SHA256SUMS` file for its wheel and sdist. Pick another version by changing both `v0.3.0`
and `0.3.0` in the URL; the [releases page](https://github.com/fredericowu/agents-office/releases) lists them.

Both tools put `agents-office-emit` and `agents-office-plugin` in their bin folder (usually `~/.local/bin`). That folder
must be on the `PATH` Claude Code starts with; `uv tool update-shell` or `pipx ensurepath` adds it. Upgrade later with
`uv tool upgrade agents-office` (or `pipx upgrade agents-office`).

Until the package is installed the plugin's hooks do nothing, and `/agents-office:office` prints the install line and
runs nothing.

## 2. Install the plugin

In a Claude Code session:

```text
/plugin marketplace add https://github.com/fredericowu/agents-office
/plugin install agents-office@agents-office
```

The first command registers this repository as a marketplace named `agents-office`; the second installs the plugin
(`<plugin>@<marketplace>`). Start a new session so the hooks and the command load. Update later
with `/plugin marketplace update agents-office`.

From a terminal the same steps are `claude plugin marketplace add ...` and `claude plugin install agents-office@agents-office`.
To try a checkout without installing: `claude --plugin-dir /path/to/agents-office/plugins/agents-office`.

## 3. Set up

Choose a mode. Cloud-hosted first: with the package and plugin installed there is nothing more to run, the first launch offers a browser approval. Otherwise run `/agents-office:office setup`; it asks two things: **self-hosted or cloud-hosted**, and the office name (default `AW's Office`, 1 to 40
characters, no `<` or `>`).

### Cloud-hosted, step by step

1. Done before this: the plain package (step 1) and the plugin (step 2).
2. Start Claude Code. On the first launch of a machine with no setup, a browser tab opens on the hosted office with a short code;
   approve it once, only if you just started Claude Code on this machine. That is the whole setup. No browser (SSH, a container)?
   Run `/agents-office:office login` or `agents-office-plugin login --no-browser`, which prints the address and the code to approve
   on any device.
3. Fallback: open the office's connect page in a browser and copy the command it shows.
4. Paste it in a terminal: `agents-office-plugin connect https://OFFICE.example.com <connect code>`. The code is single-use and
   valid for 10 minutes. It is exchanged for a token that is stored in `~/.agents-office/cloud_token` (mode `0600`), never printed
   and never written to `config.json`.
5. Start a new Claude Code session.
6. Open the office's own address in a browser.

### Self-hosted, step by step

1. Done before this: the package with the `[local]` extra (step 1) and the plugin (step 2).
2. From a terminal, before you start Claude Code: `agents-office-plugin setup --mode self-hosted --name 'My Office'` (default name `AW's Office`).
   Setup creates the keys, starts the hub on `127.0.0.1:9440` and prints `open    http://127.0.0.1:9440`. With a config in place
   the first-launch cloud login is not offered. Inside Claude Code the same is `/agents-office:office setup`, then choose **self-hosted**.
3. Start a new Claude Code session.
4. To start the server by hand instead (the hooks also restart it when it stops): `agents-office hub serve`.
5. Open `http://127.0.0.1:9440` in a browser and use any Claude Code session; its figure appears.

### Cloud-hosted (a hub that runs elsewhere)

**The short way: connect.** If the office has a connect page, open it, copy the command and run it in a terminal:

```bash
agents-office-plugin connect https://OFFICE.example.com <connect code>
```

One command checks the address (`https` only), exchanges the single-use code (valid 10 minutes) for an ingest token and the
office's public key, stores the token in `~/.agents-office/cloud_token` with mode `0600`, and turns the cloud-hosted target on
(a self-hosted target that was on stays on). It prints the office address, the install label and the day the token expires; it
never prints the token or the code, and on any failure it prints one line, exits non-zero and writes nothing. A code that is
wrong, used or older than 10 minutes gets the same answer: make a new one on the connect page. The token lasts 90 days: when
`doctor` warns about it, connect again with a new code. Then start a new Claude Code session.

The rest of this section is the manual route, for a hub without a connect page. You need three things from whoever runs the hub:

| Item | What it looks like |
|---|---|
| Hub URL | `https://...` (plain `http` is refused so a token never crosses it) |
| Ingest token | `awoi_<id>_<secret>`, shown once when it was minted |
| Hub public key | base64 text, 1216 bytes once decoded |

If you run the hub yourself, the operator side is in the hub's own documentation. A cloud-hosted office hands out ingest tokens
through its owner or admin; the token binds your plugin to one workspace and never names it in requests.

**Get the hub public key.** The simplest source is the hub operator. A hub built on the same engine as the cloud-hosted aw-office
service (its `/ingest/v1/key` route, implemented in that service's `service/ingest.py`) serves it to anyone holding a valid
token. This repository only contains the plugin and the self-hosted hub, so it cannot prove another hub does the same; if the call
below answers `404`, ask the operator for the key instead:

```bash
curl -sS -H "Authorization: Bearer $INGEST_TOKEN" https://HUB.example.com/ingest/v1/key
```

The reply is JSON: `key_id`, `public_key` (the base64 text setup asks for) and `accepted` (hex key ids, not keys, that the hub still opens; the first is current). A
`401` means the token is wrong, expired or revoked. Keep the token out of your shell history (read it from a file or a
variable that is not echoed).

**Run setup.** In Claude Code, `/agents-office:office setup`, choose cloud-hosted, then give the name, the URL and the public key.
Setup validates the URL and key, writes them to `config.json`, and defaults the privacy level to `metadata`. It does not ask
for the token. With the token already stored (by `connect`, or in `~/.agents-office/cloud_token`), `--hub-key` can be left out:
`agents-office-plugin setup --mode cloud-hosted --cloud-url 'https://HUB.example.com'` fetches the key with that token.

**Set the token.** Run in a terminal:

```bash
claude plugin configure agents-office
```

and fill `cloud_token`. It is stored in Claude's secure storage, never typed into chat and never written to `config.json`.
Then run `/agents-office:office doctor` and expect every line `ok`. Open the hub's own address in a browser to see the office.

### Self-hosted (on this machine)

Choose self-hosted. Setup then:

1. writes `~/.agents-office/config.json` (mode `0600`, no secrets) and a per-install salt,
2. creates the hub's sealing key and the ingest token under `~/.agents-office/` (mode `0600`),
3. starts the hub on `127.0.0.1:9440`,
4. sends one sealed self-test batch and prints `test    sealed self-test batch: ok`,
5. prints `open    http://127.0.0.1:9440`.

Open that address in a browser. A new office is empty and says "waiting for activity" until a Claude Code session does
something; start or continue any session and its figure appears. Default privacy level: `labels`.

The hooks restart the hub if it stopped, so you do not need to keep a terminal open.

Setup can also run without the questions, from a terminal:

```bash
agents-office-plugin setup --mode self-hosted --name 'My Office' [--port 9440] [--dj] [--privacy metadata] [--open]
```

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

### Switch between them

Run `/agents-office:office setup` again and choose the other one, or run the matching `agents-office-plugin setup --mode ...`
line above. Name, privacy level and the other settings are kept, and the first target stays on (see Auto-connect: use
`disconnect` to stop it). Going to cloud-hosted still needs the token (step 4);
going back to self-hosted needs the `[local]` extra (`uv tool install --force "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"`). Setup only changes where
new events go: it does not move history from one hub to the other. To stop sending for a while, use `/agents-office:office pause`.

### Verify

1. `/agents-office:office status` (or `agents-office-plugin status`) shows `mode local` for self-hosted or `mode cloud` for
   cloud-hosted, the hub address, token and key presence, and spooled batches.
2. `/agents-office:office doctor` (or `agents-office-plugin doctor`) prints one line per check; every line should say `ok`.
   Self-hosted adds a hub-answers check and a sealed self-test; cloud-hosted needs the token.
3. Open the office address in a browser and start or continue a Claude Code session: its figure appears.

## 4. Everyday commands

`/agents-office:office` with no argument prints the office address. Subcommands:

| Command | Does |
|---|---|
| `setup` | Choose self-hosted or cloud-hosted (re-run any time to change mode, name or privacy). |
| `status` | Mode, privacy, hub address, token and key presence, spooled batches. |
| `pause` / `resume` | Stop or restart sending. Nothing is sent while paused. |
| `doctor` | One line per check; exit status is non-zero if any fails. |
| `clear` | End the sessions this machine still tracks (for a figure that is stuck). |
| `key rotate` | Self-hosted only: retire the sealing key and mint a new one. |

## 5. The self-hosted server from a terminal

The plugin starts the hub for you. To run or inspect it by hand, use the `agents-office` command the package installed
(`agents-office hub serve`), or from a checkout:

```bash
git clone https://github.com/fredericowu/agents-office
cd agents-office
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[local]"

agents-office hub serve                         # http://127.0.0.1:9440
agents-office hub --port 9500 --name "My Office" --dj serve
agents-office hub status [--json]               # running or not, keys present; never prints the token
```

Options go before `serve`: `--data-dir` (default `$AGENTS_OFFICE_HOME`, else `~/.agents-office`), `--port` (default `9440`;
the host is always `127.0.0.1`), `--name`, `--dj`. A hub started this way and the plugin share the data directory, so use
the same one if you want sessions to reach it.

## 6. Keys and tokens

**Self-hosted.** The sealing key and the ingest token are created on first start and never leave the machine.

- Rotate the sealing key: `/agents-office:office key rotate` (or `agents-office hub key rotate`). The old key still opens
  batches for 24 hours, so spooled and in-flight events are not lost.
- Start from scratch: `agents-office hub clear --yes` deletes the keys and the token (stop the hub first, then run any command to restart it).
- Neither command prints the token.

**Cloud-hosted.** The hub holds the private key and rotates it itself; a rotated key stays accepted for a grace period. After a
rotation, get the new public key from the operator (or the `curl` above where the hub serves it; `key_id` changes) and run `/agents-office:office setup` again with it. To replace a
token: ask the hub's owner to mint a new one and revoke the old, then `claude plugin configure agents-office`.

## 7. Privacy level

Each event carries a kind, a salted hash of the session id, a timestamp, a project label, the tool name, and for subagents
their type. Prompts, tool input and output, errors, assistant text, the transcript path, the full working directory and the
raw session id are never sent at any level.

| Level | Project | Subagent type | MCP tool names | Default for |
|---|---|---|---|---|
| `labels` | folder name | real type | as is | Self-hosted |
| `metadata` | salted hash | `subagent` | collapsed to `mcp` | Cloud-hosted |

Change it with `/agents-office:office setup --privacy metadata` (or `labels`), or the plugin's `privacy` option. To rename or
hide projects, edit `~/.agents-office/config.json`:

```json
{"privacy": {"level": "labels", "aliases": {"my-repo": "Project X"}, "exclude_projects": ["scratch"]}}
```

Keep the rest of the file as setup wrote it.

## 8. The rooftop DJ (off by default)

While the flag is off, no DJ route exists and the DJ script is never loaded. Turn it on with `setup --dj` (self-hosted), or
`agents-office hub --dj serve`, or set `"dj": {"enabled": true}` in `config.json`. Turn it off by setting `enabled` to `false`
there; setup has no off switch. Restart the hub after changing it (`pkill -f "agents_office hub"`, then run any command).

## 9. Troubleshooting

Run `/agents-office:office doctor` first. It checks, in order: Python version, package, crypto (X-Wing), whether
`agents-office-emit` is on `PATH` (`hooks`), a leftover venv from an older plugin, `config.json`,
its permissions (must be `0600`), the hub public key, the ingest token, and for self-hosted the hub dependencies, whether the hub
answers, a sealed self-test, then the spool and the paused flag. Each line says `ok` or `FAIL` with a hint.

| Symptom | Likely cause and fix |
|---|---|
| `/agents-office:office` only prints an install line | The package is not installed, or not on `PATH`. Run `uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"` (the GitHub Release line in step 1), then start a new session. |
| `hooks FAIL` | `agents-office-emit` is not on the `PATH` Claude Code sees, so the hooks send nothing. Run `uv tool update-shell` (or `pipx ensurepath`) and restart Claude Code. |
| `old venv` | `~/.agents-office/venv` is left from an older plugin that built its own venv. It is no longer used; delete it. |
| `crypto FAIL` | The installed `cryptography` lacks ML-KEM. Reinstall: `uv tool install --force "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"`. |
| `ImportError: cannot import name 'mlkem'` during setup | A `PYTHONPATH` from another Python install is shadowing the package. Run Claude Code from a shell where `PYTHONPATH` is unset (`env -u PYTHONPATH claude`). |
| `hub deps FAIL` | The package was installed without the local extras. Run `uv tool install --force "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"`. |
| `hub ... does not answer` | The port is busy or the hub failed to start. Read `~/.agents-office/run/hub.log`; try `setup --port 9500`. |
| `token missing` in cloud-hosted mode | Run `agents-office-plugin connect <url> <code>` with a code from the office's connect page, or `claude plugin configure agents-office` and set `cloud_token`. |
| `connect: the code was refused` | The code is wrong, already used or older than 10 minutes. Make a new one on the connect page. |
| `connect: ... (if it is refused next time, make a new code)` | The office was busy or unreachable. Run the same command again; if it says the code is wrong or used, make a new one on the connect page. |
| `cloud-hosted mode needs --cloud-url https://...` | The URL must be `https://`. |
| `cloud-hosted mode needs --hub-key` | The key must be the base64 `public_key` from `/ingest/v1/key` (1216 bytes decoded), or run `connect` first and leave `--hub-key` out. |
| Spool shows waiting batches | The hub was unreachable. They are sealed and sent when it answers. When cloud-hosted, check the URL and token. |
| A figure is stuck | `/agents-office:office clear`. |
| Nothing appears | `status`: check it is not `PAUSED`, and that the mode is the one you meant. |

Hooks never print and never fail a session. Events are kept in `~/.agents-office/spool/` while the hub is down.

## Appendix: the engine as a library

```bash
pip install agents-office            # engine and bundled frontend
pip install "agents-office[web]"     # plus the HTTP ingest route
```

Requires Python 3.11 or newer. Optional extras: `web` (FastAPI ingest), `re2` (linear-time world rules), `keyring` (OS key custody).

## Appendix: plugin install notes

```text
/plugin marketplace add https://github.com/fredericowu/agents-office
/plugin install agents-office@agents-office
```

The first command registers this repository as a marketplace (named `agents-office`). The second installs the
`agents-office` plugin from it (`<plugin>@<marketplace>`). Update with `/plugin marketplace update agents-office`.
On Claude Code 2.1.275 or later the one-step form `/plugin install agents-office --marketplace https://github.com/fredericowu/agents-office` also works.

While the repository is private, the machine must have GitHub access to it. Once it is public, no extra setup is needed.

The plugin lives in `plugins/agents-office/`; the marketplace at the repository root points at that folder. The plugin
version always equals the PyPI version; CI fails if they drift (`scripts/check_release.py`). The plugin and the package
update separately, so after a plugin update also run `uv tool upgrade agents-office`.

## Appendix: after launch: the official Anthropic plugin directory

Submitting to Anthropic's directory is optional and is not needed for the marketplace install above. Process as documented at
<https://code.claude.com/docs/en/plugins/publish> (section "Submit to Anthropic's directory"), checked 2026-12-26:

1. Run `claude plugin validate plugins/agents-office --profile directory --strict` and fix what it reports
   (the icon is `plugins/agents-office/.claude-plugin/icon.png`).
2. Work through the pre-submission checklist: <https://claude.com/docs/plugins/pre-submission-checklist>.
3. Review which components load outside Claude Code: <https://claude.com/docs/plugins/platform-support>.
4. Publish the `agents-office` package to PyPI first: the plugin's install line points at it.
5. Submit in the developer portal: <https://claude.ai/directory/manage>. It needs a paid claude.ai plan
   (on Team or Enterprise, a role allowed to submit, such as Owner) and a GitHub repository that holds the plugin.

The `claude-plugins-official` marketplace is separate and does not take submissions through the portal. Re-check the
linked pages before submitting; the process may change.
