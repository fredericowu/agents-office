# Privacy policy

agents-office is a watch-only office view of your Claude Code sessions. This page says what the plugin collects, where
it goes, how long it is kept and who is responsible for it. The technical detail is in the README sections
"Privacy: what is sent" and "Encryption and the threat model".

## What is collected

For each Claude Code hook event the plugin builds one small record: the event kind (prompt, tool start, stop and so
on), a salted hash of the session id, a timestamp, a project label, the tool name and, for subagents, their type. An
event from a CLI other than Claude Code also names that CLI (`codex`, for example); a Claude Code event does not.

**Never collected, at any privacy level:** prompts, tool input or output, errors, assistant text, the transcript path,
the full working directory, notification text, and the raw session id. A test (`tests/test_plugin_emitter.py`) fails
if any of these appear in a batch.

| Privacy level | Project label | Subagent type | MCP tool names |
|---|---|---|---|
| `labels` (Local default) | project folder name | real type | as is |
| `metadata` (Cloud default) | salted hash | `subagent` | collapsed to `mcp` |

## Where it goes

- **Local mode:** records are sealed on your machine and sent to a hub on `127.0.0.1`. Nothing leaves your machine.
- **Cloud mode:** records are sealed with the hub's public key (when the Python cryptography library is available) and sent over
  `https://` to the hosted office URL you configure. Plain `http` is refused. The plugin sends nothing anywhere else and has no analytics or tracking of its own.

### Without the cryptography library

Sealing needs the Python `cryptography` library. It is optional: the plugin runs without it, from its own bundled standard-library code, and uses it when the launcher's Python has it (for example in `~/.agents-office/venv`, which `/agents-office:office doctor` tells you how to create; the plugin never runs those commands). If it is missing, nothing leaves your machine
for a self-hosted hub, and nothing leaves for a cloud-hosted office unless that office says it accepts unsealed events. In that
case only, events are sent as plain JSON over `https://` at privacy `metadata` (salted hashes for project names, no real subagent
types, MCP tools collapsed), whatever level you set. They are never written to the spool, and a send that fails is dropped. The
plugin tells you with one line at session start, at most once a day, and `/agents-office:office doctor` shows how to turn sealing on.

### Device login (first launch, `login`)

With no setup on the machine, the first Claude Code launch contacts the default hosted office once to start a login (turn this
off with the plugin option `mode` set to `off` or `local`; the address is in the README, Auto-connect, and the `cloud_url`
option replaces it). That call sends **one label for the machine**: its host name, reduced to letters, digits, space, `.`, `_`
and `-` and cut to 64 characters, so the person approving can recognise it. Nothing else about you or the machine is sent.
The office answers with a short code that you approve in a browser. After approval the office returns an ingest token
and its public key. They are stored on your machine in `~/.agents-office/cloud_token` (mode `0600`) and `config.json`. The
login's device code is kept in memory only and is never written to disk or printed. If you never approve, nothing else is sent.
A later launch prints at most one reminder line a day. The same flow runs on demand with `/agents-office:office login`.

## How it is used

The records are used only to draw the office: a figure per session, which floor it is on, and counts in the header.
They are not used for advertising, profiling or model training.

## Retention

- Events that cannot be delivered wait in a sealed local spool, `~/.agents-office/spool/`, until the hub answers.
- The hub keeps its keys and state in its data directory (`~/.agents-office/` by default) on the machine it runs on.
- In Cloud mode, retention is set by whoever operates the hub you point the plugin at (see below).

You can delete everything the plugin keeps by removing `~/.agents-office/` (or running
`/agents-office:office clear` for stuck sessions only) and uninstalling the plugin.

## Who is responsible

In Local mode the data stays with you. In Cloud mode the **operator of the hub** you configure receives the sealed
records, holds the private key and can read them. The plugin's authors do not run a hub and receive no data. Only
configure a Cloud URL for an office you trust or run yourself.

## Your controls

`/agents-office:office pause` stops sending, `mode: off` disables the plugin, `privacy: metadata` hashes project
names, and `~/.agents-office/config.json` can alias or exclude projects.

## Contact

Questions, privacy requests and data-deletion requests: info@tekflox.com, or open an issue at
https://github.com/fredericowu/agents-office/issues. For a security problem, follow `SECURITY.md` instead. Changes to this policy are made in this file and appear in the repository history.
