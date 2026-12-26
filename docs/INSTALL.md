# Install

This guide takes a clean machine to a running office. Pick one path:

- **Local**: the office runs on your machine, on `127.0.0.1`. Nothing leaves it. Start here.
- **Cloud**: your sessions report to an office hub that someone runs for you (a hosted service or your own server).

Either way you install the same Claude Code plugin and run `/agents-office:office setup` once.

## Requirements

- Claude Code 2.1.275 or later.
- macOS or Linux.
- Python 3.11 or newer on `PATH` (`python3.11`, `python3.12`, `python3.13` or `python3`). `uv` is optional and makes the first build faster.
- On Debian or Ubuntu: `sudo apt install python3-venv` if it is not there yet.
- Network access to GitHub and to PyPI for the first setup (the plugin builds a private venv and installs its own dependencies).

## 1. Install the plugin

In a Claude Code session:

```text
/plugin marketplace add https://github.com/fredericowu/agents-office
/plugin install agents-office@agents-office
```

The first command registers this repository as a marketplace named `agents-office`; the second installs the plugin
(`<plugin>@<marketplace>`). Start a new session so the hooks and the command load. Update later
with `/plugin marketplace update agents-office`.

From a terminal the same steps are `claude plugin marketplace add ...` and `claude plugin install agents-office@agents-office`.
To try a checkout without installing: `claude --plugin-dir /path/to/agents-office`.

## 2. Set up

Run `/agents-office:office setup`. It asks two things: **Local or Cloud**, and the office name (default `AW's Office`, 1 to 40
characters, no `<` or `>`). The first run builds a venv under `~/.agents-office/venv`, which can take a minute.

### Local (self-hosted on this machine)

Choose Local. Setup then:

1. writes `~/.agents-office/config.json` (mode `0600`, no secrets) and a per-install salt,
2. builds the venv (`uv` when installed, else `python3 -m venv`),
3. creates the hub's sealing key and the ingest token under `~/.agents-office/` (mode `0600`),
4. starts the hub on `127.0.0.1:9440`,
5. sends one sealed self-test batch and prints `test    sealed self-test batch: ok`,
6. prints `open    http://127.0.0.1:9440`.

Open that address in a browser. A new office is empty and says "waiting for activity" until a Claude Code session does
something; start or continue any session and its figure appears. Default privacy level: `labels`.

The hooks restart the hub if it stopped, so you do not need to keep a terminal open.

Setup can also run without the questions, from a shell (use the plugin's `hooks/office` launcher; under an installed plugin it
lives in Claude's plugin cache, so the slash command is simpler):

```bash
hooks/office setup --mode local --name 'My Office' [--port 9440] [--dj] [--privacy metadata] [--open]
```

### Cloud (a hub that runs elsewhere)

You need three things from whoever runs the hub:

| Item | What it looks like |
|---|---|
| Hub URL | `https://...` (plain `http` is refused so a token never crosses it) |
| Ingest token | `awoi_<id>_<secret>`, shown once when it was minted |
| Hub public key | base64 text, 1216 bytes once decoded |

If you run the hub yourself, the operator side is in the hub's own documentation. A hosted office hands out ingest tokens
through its owner or admin; the token binds your plugin to one workspace and never names it in requests.

**Get the hub public key.** The simplest source is the hub operator. A hub built on the same engine as the hosted aw-office
service (its `/ingest/v1/key` route, implemented in that service's `service/ingest.py`) serves it to anyone holding a valid
token. This repository only contains the plugin and the local hub, so it cannot prove another hub does the same; if the call
below answers `404`, ask the operator for the key instead:

```bash
curl -sS -H "Authorization: Bearer $INGEST_TOKEN" https://HUB.example.com/ingest/v1/key
```

The reply is JSON: `key_id`, `public_key` (the base64 text setup asks for) and `accepted` (hex key ids, not keys, that the hub still opens; the first is current). A
`401` means the token is wrong, expired or revoked. Keep the token out of your shell history (read it from a file or a
variable that is not echoed).

**Run setup.** In Claude Code, `/agents-office:office setup`, choose Cloud, then give the name, the URL and the public key.
Setup validates the URL and key, writes them to `config.json`, and defaults the privacy level to `metadata`. It does not ask
for the token.

**Set the token.** Run in a terminal:

```bash
claude plugin configure agents-office
```

and fill `cloud_token`. It is stored in Claude's secure storage, never typed into chat and never written to `config.json`.
Then run `/agents-office:office doctor` and expect every line `ok`. Open the hub's own address in a browser to see the office.

## 3. Everyday commands

`/agents-office:office` with no argument prints the office address. Subcommands:

| Command | Does |
|---|---|
| `setup` | Choose Local or Cloud (re-run any time to change mode, name or privacy). |
| `status` | Mode, privacy, hub address, token and key presence, spooled batches. |
| `pause` / `resume` | Stop or restart sending. Nothing is sent while paused. |
| `doctor` | One line per check; exit status is non-zero if any fails. |
| `clear` | End the sessions this machine still tracks (for a figure that is stuck). |
| `key rotate` | Local only: retire the sealing key and mint a new one. |

## 4. The local server from a terminal

The plugin starts the hub for you. To run or inspect it by hand, install the engine and use the `agents-office` command:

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

## 5. Keys and tokens

**Local.** The sealing key and the ingest token are created on first start and never leave the machine.

- Rotate the sealing key: `/agents-office:office key rotate` (or `agents-office hub key rotate`). The old key still opens
  batches for 24 hours, so spooled and in-flight events are not lost.
- Start from scratch: `agents-office hub clear --yes` deletes the keys and the token (stop the hub first, then run any command to restart it).
- Neither command prints the token.

**Cloud.** The hub holds the private key and rotates it itself; a rotated key stays accepted for a grace period. After a
rotation, get the new public key from the operator (or the `curl` above where the hub serves it; `key_id` changes) and run `/agents-office:office setup` again with it. To replace a
token: ask the hub's owner to mint a new one and revoke the old, then `claude plugin configure agents-office`.

## 6. Privacy level

Each event carries a kind, a salted hash of the session id, a timestamp, a project label, the tool name, and for subagents
their type. Prompts, tool input and output, errors, assistant text, the transcript path, the full working directory and the
raw session id are never sent at any level.

| Level | Project | Subagent type | MCP tool names | Default for |
|---|---|---|---|---|
| `labels` | folder name | real type | as is | Local |
| `metadata` | salted hash | `subagent` | collapsed to `mcp` | Cloud |

Change it with `/agents-office:office setup --privacy metadata` (or `labels`), or the plugin's `privacy` option. To rename or
hide projects, edit `~/.agents-office/config.json`:

```json
{"privacy": {"level": "labels", "aliases": {"my-repo": "Project X"}, "exclude_projects": ["scratch"]}}
```

Keep the rest of the file as setup wrote it.

## 7. The rooftop DJ (off by default)

While the flag is off, no DJ route exists and the DJ script is never loaded. Turn it on with `setup --dj` (Local), or
`agents-office hub --dj serve`, or set `"dj": {"enabled": true}` in `config.json`. Turn it off by setting `enabled` to `false`
there; setup has no off switch. Restart the hub after changing it (`pkill -f "agents_office hub"`, then run any command).

## 8. Troubleshooting

Run `/agents-office:office doctor` first. It checks, in order: Python version, package, crypto (X-Wing), `config.json`,
its permissions (must be `0600`), the hub public key, the ingest token, and for Local the hub dependencies, whether the hub
answers, a sealed self-test, then the spool and the paused flag. Each line says `ok` or `FAIL` with a hint.

| Symptom | Likely cause and fix |
|---|---|
| `crypto FAIL` | The venv lacks a `cryptography` with ML-KEM. Delete `~/.agents-office/venv` and re-run setup to rebuild it. |
| `ImportError: cannot import name 'mlkem'` during setup | A `PYTHONPATH` from another Python install is shadowing the plugin venv. Run setup from a shell where `PYTHONPATH` is unset (`env -u PYTHONPATH claude`). |
| `hub deps FAIL` | The venv was built without the local extras. Re-run setup. |
| `hub ... does not answer` | The port is busy or the hub failed to start. Read `~/.agents-office/run/hub.log`; try `setup --port 9500`. |
| venv build fails on Debian or Ubuntu | `sudo apt install python3-venv`, then re-run setup. |
| `token missing` in Cloud | Run `claude plugin configure agents-office` and set `cloud_token`. |
| `cloud mode needs --cloud-url https://...` | The URL must be `https://`. |
| `cloud mode needs --hub-key` | The key must be the base64 `public_key` from `/ingest/v1/key` (1216 bytes decoded). |
| Spool shows waiting batches | The hub was unreachable. They are sealed and sent when it answers. In Cloud, check the URL and token. |
| A figure is stuck | `/agents-office:office clear`. |
| Nothing appears | `status`: check it is not `PAUSED`, and that the mode is the one you meant. |

Hooks never print and never fail a session. Events are kept in `~/.agents-office/spool/` while the hub is down.

## Appendix: from PyPI (engine only)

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

The plugin version always equals the PyPI version; CI fails if they drift (`scripts/check_release.py`).

## Appendix: after launch: the official Anthropic plugin directory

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
