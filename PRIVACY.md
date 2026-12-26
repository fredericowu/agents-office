# Privacy policy

agents-office is a watch-only office view of your Claude Code sessions. This page says what the plugin collects, where
it goes, how long it is kept and who is responsible for it. The technical detail is in the README sections
"Privacy: what is sent" and "Encryption and the threat model".

## What is collected

For each Claude Code hook event the plugin builds one small record: the event kind (prompt, tool start, stop and so
on), a salted hash of the session id, a timestamp, a project label, the tool name and, for subagents, their type.

**Never collected, at any privacy level:** prompts, tool input or output, errors, assistant text, the transcript path,
the full working directory, notification text, and the raw session id. A test (`tests/test_plugin_emitter.py`) fails
if any of these appear in a batch.

| Privacy level | Project label | Subagent type | MCP tool names |
|---|---|---|---|
| `labels` (Local default) | project folder name | real type | as is |
| `metadata` (Cloud default) | salted hash | `subagent` | collapsed to `mcp` |

## Where it goes

- **Local mode:** records are sealed on your machine and sent to a hub on `127.0.0.1`. Nothing leaves your machine.
- **Cloud mode:** records are sealed with the hub's public key and sent over `https://` to the hosted office URL you
  configure. Plain `http` is refused. The plugin sends nothing anywhere else and has no analytics or tracking of its own.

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

Questions and requests: open an issue at https://github.com/fredericowu/agents-office/issues. For a security problem,
follow `SECURITY.md` instead. Changes to this policy are made in this file and appear in the repository history.
