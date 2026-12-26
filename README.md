# agents-office

The engine behind a watch-only 3D office for AI agents at work: the hub and reducer that turn run
events into a live scene, the world document and its validator, sealed push ingest
(X-Wing hybrid KEM + ChaCha20-Poly1305), and the bundled browser frontend.

Status: private, pre-release. Licensed under Apache-2.0.

```bash
pip install -e ".[test]"
pytest
```

## The Claude Code plugin

This repository is also a Claude Code plugin marketplace with one plugin, `agents-office`. Its hooks send one small,
sealed event per hook to an office hub, and the office shows each session working, waiting on you (BLOCKED, on the
Concierge floor) and leaving.

Install (Claude Code 2.1.275 or later; macOS or Linux; Python 3.11+ on `PATH`):

```bash
claude plugin marketplace add https://github.com/fredericowu/agents-office
claude plugin install agents-office@agents-office
```

Then, in a Claude Code session, run `/agents-office:office setup`. It asks Local or Cloud and the office name (default
`AW's Office`), builds a venv under `~/.agents-office/venv` (with `uv` when it is installed, else `python3 -m venv`),
creates the sealing key and the ingest token, starts the hub on `127.0.0.1:9440` and prints the address to open.
To try a checkout without installing: `claude --plugin-dir /path/to/agents-office`.

`/agents-office:office` subcommands: none (print the address), `setup`, `status`, `pause`, `resume`, `doctor`,
`clear` (end sessions whose figure is stuck), `key rotate`.

What is never sent, at any privacy level: prompts, tool input or output, errors, assistant text, the transcript path,
the full working directory, notification text and the raw session id. `labels` (Local default) shows the project folder
name and subagent types; `metadata` (Cloud default) hashes the project and collapses MCP tool names.

When the hub is down, events are kept in `~/.agents-office/spool/` (sealed: the hooks can write but not read it) and
sent when it answers again; the next hook restarts a Local hub. Hooks never print, never fail a session, and the
terminal ones (`Stop`, `SessionEnd`) return in well under 150 ms because a detached child does the sending.

Troubleshooting: `/agents-office:office doctor` names what is broken. The hub log is `~/.agents-office/run/hub.log`.
On Debian or Ubuntu a failed venv build usually means `apt install python3-venv`. After changing the office name,
stop the hub (`pkill -f "agents_office hub"`) and run any command again to restart it.

## Layout

- `agents_office/` is the package. Modules are imported by path (`agents_office.hub`, `.world`,
  `.static`, `.scope`, `.seal`); the package root re-exports nothing, so importing `seal` never pulls in the hub.
- `agents_office/testing/` is the contract suite a consumer runs against its own `Source`, ingest auth and seed.
- `tests/` holds the engine's own tests, including the seal golden vectors and the X-Wing vectors.

## CI

`.github/workflows/test.yml` runs the suite on four GitHub-hosted platforms: `ubuntu-24.04` (Linux x64),
`ubuntu-24.04-arm` (Linux arm64), `macos-15` (macOS arm64) and `macos-15-intel` (macOS x64). Each leg asserts the
platform it ran on and installs with `--only-binary=:all:`, so a missing wheel fails instead of compiling.

## Source of truth

This repository is produced from the application that embeds it; the application vendors it back by tag.
Change it through that flow rather than editing a vendored copy.
