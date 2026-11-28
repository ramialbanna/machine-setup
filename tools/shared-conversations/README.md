# Automatic shared conversation refresh

This local, standard-library-only tool keeps the private `CONVERSATIONS.md` and
`Conversations/` copies in each mapped project current. It never edits app history,
changes native project membership, reads authentication cookies, calls a provider
API, uploads transcripts, or commits private archives.

## Sources and freshness

| Source | Automatic input |
|---|---|
| Codex | Read-only SQLite project assignments and saved JSONL/Zstandard rollouts; visible user/assistant messages only |
| Claude Code | Canonical project-bucket JSONL files; user/assistant text only |
| Local Claude Cowork | Explicit project UUID membership and its local audit JSONL |
| Claude cloud chat | Downloaded account exports; existing copies remain dated snapshots without a live cloud connection |

Native chats are not imported into the other app. Both apps read the same local
text files through their existing project folders. This is local to one Mac;
neither Git nor this tool transfers raw histories or ignored archives to WS2.

The installed Codex refresh automation runs every five minutes when its scheduler
is available. Sleeping/offline Macs and paused/closed scheduling can delay runs.
Streaming text appears after the app saves it. Each project links to
`Conversations/SYNC-STATUS.md`, which states the scan time and cloud limitation.

## Run

Requires Python 3.14+ for standard-library Zstandard support, Git, and macOS/Linux
file locking. No pip installation is needed.

```sh
python3 -B tools/shared-conversations/sync.py --check
python3 -B tools/shared-conversations/sync.py
python3 -B -m unittest discover -s tools/shared-conversations -p test_sync.py -v
```

Defaults are `~/code/projects.json` and
`~/.local/state/shared-conversations/`. The catalog must identify the actual local
folders and both app project IDs. All archives inside Git repositories must
already be ignored; missing exclusions fail the write preflight.

On WS1 the installed copies live in `~/.local/share/shared-conversations/` and
the on-demand entrypoint is `~/.local/bin/refresh-shared-conversations`.
Use that entrypoint before reading history when an immediate refresh is needed.

## Claude cloud exports

Download an account export into the private
`~/code/scratch/claude-exports/inbox/`, as a ZIP or a `conversations.json` file.
ZIP contents are read without extraction. Recognizable Claude/Anthropic/data ZIP
files at the top of Downloads are also checked. There is no automatic account
export request or session-cookie use.

Known conversation IDs use their reviewed project mapping. A future export that
includes `project_uuid` can also supply an exact mapped project. Otherwise new
cloud chats are counted as unmapped rather than guessed by title. After reviewing
their correct projects, add `conversation-id: claude-project-uuid` entries to the
private `~/.local/state/shared-conversations/cloud-project-map.json`; the next run
reimports the export using that mapping.

`SYNC-STATUS.md` does not describe cloud snapshots as live. The previous November
27 copies, including the manually captured four-message conversation, are retained
if an export omits them. Fresh cloud content still requires a new account export.

## Preservation and privacy

Updates are locked against overlapping runs and use private atomic file writes.
Unchanged sources are skipped; incomplete JSONL tails wait for the next run.
Unavailable or shorter sources retain their prior copies and report a warning.
Moved conversations replace only owned generated files after the new copy exists.
Non-generated documents and symlink destinations are refused.

The verified November 27 credential/contact/identifier filters are retained.
Pattern filtering is not a semantic privacy guarantee. Original histories and
the dated backup remain unchanged. Logs contain counts, codes and IDs rather
than transcript content or exception messages.

Exit status: `0` completed, `2` completed with source warnings, `1` failed.
An overlapping run exits successfully with `already_running`. Private status is
in `~/.local/state/shared-conversations/status.json`; a failed run records its
exception type in `last-error.json` without replacing prior transcript copies.

## WS2

Install and test separately on the MacBook Pro after checking its actual paths,
app IDs, native histories and Python availability. Do not copy WS1's native app
databases or assume its absolute source paths work on WS2. The WS1 task does not
verify or enable scheduling on the MacBook.
