# Shared agent contract

This file is the behavior source of truth for Cursor, Claude Code, Codex, and VS Code Copilot. App-specific files (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor user rules) are thin adapters. If they disagree, this file wins for tooling/layout; the Obsidian vault protocol in `~/.claude/CLAUDE.md` still wins for session logging.

## Sources of truth

| Layer | Canonical | Local working copy |
|---|---|---|
| Code | `github.com/ramialbanna/<repo>` | `/Users/ramialbanna-personal/Claude/<repo>` |
| Knowledge / decisions | Obsidian vault | Obsidian app |
| Shared tasks / status | Notion **task board only** — links to GitHub issues | Codex Notion plugin |
| Secrets | Keychain / env / GitHub Secrets | `~/.secrets/` (never in `~/Claude`) |

Obsidian vault (do not duplicate as a second wiki):

`/Users/ramialbanna-personal/Library/Mobile Documents/com~apple~CloudDocs/ObsidianVault`

Inventory map: `Topics/Tooling Alignment.md` in that vault.

## Hard rules

1. Work in `~/Claude/<repo>`. Do not create project clones under `~/Documents`, `~/Documents/GitHub`, or `~/Documents/Codex` (those are iCloud Desktop & Documents).
2. Open Cursor / VS Code on the repo folder, not the home directory.
3. One local git clone per GitHub remote. Do not treat GitHub Desktop copies in `Documents/GitHub` as canonical.
4. Search the Obsidian vault before cloning or re-researching a known project.
5. Notion is not a wiki. Do not copy architecture docs into Notion. Tasks there must link a GitHub issue.
6. Do not write into Obsidian `Hermes/` or `ClaudeMemory/` mirrors. Those are derived.
7. Do not edit both `~/Claude/tools/gstack` and `~/.claude/skills/gstack` as if they were independent sources. Claude runtime skills are what sessions execute.
8. Never commit or paste secrets. If you find plaintext credentials in a project folder, stop and move them to `~/.secrets/`.

## Product homes (cannot live inside `~/Claude`)

- Claude Code: `~/.claude`
- Codex: `~/.codex`
- Cursor: `~/.cursor` and Cursor User settings
- VS Code: `~/.vscode` and Code User settings
- Vault sync tooling: `~/claude-vault` (not the notes vault)

## Current GitHub map

| Remote | Local (intended) | Notes |
|---|---|---|
| `TAVEnterprise` | `~/Claude/tav-aip` | Active clone |
| `TAV-VAIP` | move later into `~/Claude` | Desktop clone still at `~/Documents/GitHub/TAV-VAIP` — leave until compared |
| `tav-inventory-bot` | `~/Claude/tav-inventory-bot` | Private GitHub repo; `~/code/tav-inventory-bot` has no `.git` |
| `machine-setup` | `~/Claude/setup` | This contract lives here |
| `cowork-os` | `~/cowork-os` | Weekly review OS; knowledge still goes to Obsidian |
| `opsengine` | preservation under `~/Claude/opsengine-preservation-2026-10-05` | Public GitHub repo also exists |
| `gstack` (upstream) | `~/Claude/tools/gstack` | `garrytan/gstack`; not a ramialbanna repo |

New repos: clone into `~/Claude/<name>`, then `move_agent_to_root` in Cursor before editing.

## MCP

- Cursor / VS Code: Obsidian vault via filesystem MCP; GitHub.com via `gh` (not Cursor Origin unless the repo is actually on Origin).
- Codex: Notion plugin is allowed **for the task board**.
- Do not add Notion as a documentation MCP in Cursor or Claude.
