# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project state

Skill Workshop is a service for publishing, versioning, translating and distributing Agent Skills packages. **No application code exists yet**, so there are no build, lint or test commands. The design lives in `references/SPEC.md` (English) and `references/SPEC_ko.md` (Korean). They are a translation pair: change both together. Read the relevant SPEC section before designing or implementing anything. `references/ARCHITECTURE.md` (Korean pair `ARCHITECTURE_ko.md`) records the chosen minimum architecture, module boundaries, milestones and decisions; follow it, and update both files when a decision changes.

Planned stack (SPEC §1, §8): one Django application plus PostgreSQL as the minimum deployment, and Django OAuth Toolkit for the authorization server. Gitea, machine translation, a background worker and a Caddy reverse proxy are optional integrations (SPEC §10 backlog) and must not become baseline requirements.

## Architecture invariants

These rules span several SPEC sections and are easy to break in isolation:

- **Layering.** Web views, the REST API (`/api`) and remote MCP (`/mcp`) are thin adapters over the same Django application services. Domain rules (identity, immutable revisions, publication pointer, editions) stay independent of HTTP, Git and model providers.
- **Two independent digests.** The package revision ID (`sha256:…`, prefix `skill-package-v1`) covers only the installable package. The reader edition digest (prefix `skill-edition-v1`) covers the static HTML export. Changing a translation or the renderer changes only the edition digest, never the package digest. Both use the byte-exact manifest algorithm in SPEC §3.
- **Immutability and publish.** Drafts are mutable. Review, approval and publish bind to a frozen digest. Publish and rollback are the same transactional pointer move with an expected-current check (conflict → 409) and an appended audit event.
- **Original bytes are preserved.** Import/export keeps file contents and line endings byte for byte. Bundled scripts are never executed during import or rendering.
- **Access control.** Check access on every list, detail and download, including digest URLs, edition assets and manifests. Return 404 for resources the caller cannot see and 403 for forbidden actions on visible ones. Blob deduplication never grants cross-skill access. Database grants are rechecked on every request, even with an unexpired JWT. New revisions start private. Making one public is a separate audited action.
- **Separation of duties.** An editor of a candidate cannot approve it. Service identities (Gitea import, evaluation worker) can never approve or publish.

SPEC §9 lists the acceptance criteria that any implementation must satisfy.

## Harness commands

- `bash instructions/agent-db.sh timestamp` prints the datetime format used in `completed.log`.
- `bash instructions/agent-db.sh instruction-complete <uuid> <summary>` appends the log line and syncs the database. You still have to set `DONE` in the file and move it to `instructions/.completed/<UUID>.md` yourself.

## Agent harness

agent-harness-tui only created this initial layout and is no longer used. There is no `harness.toml` or lock file: edit this section directly, and keep `CLAUDE_ko.md` in sync.

### Paths

- `instructions/`: active work instructions.
- `instructions/.completed/<UUID>.md`: completed instructions. `.gitkeep` keeps the empty directory in Git.
- `instructions/completed.log`: completion log, append-only.
- `references/`: reference documents.
- `.skills/<id>/`: canonical skill packages. Read `SKILL.md` there when its topic comes up; listing a path here does not make an agent discover it automatically.
- `.output/`: generated output. One-way: never read it back as input. Not tracked by Git.
- `instructions/agent.db`: backlog (`backlog` table) and instruction status (`instructions` table), not tracked by Git. Manage it with `bash instructions/agent-db.sh <command>` or `pwsh -File instructions/agent-db.ps1 <command>` (run without arguments for the command list; needs the `sqlite3` CLI). `instructions/completed.log` stays the source of truth for completed instructions: the scripts only append to it and sync the database from it. Set `AGENT_DB_ACTOR` to record who made a change. Do not change the schema.

### Instructions

- One instruction per file: `instructions/NNNN_short-name.md`, where `NNNN` is a 4-digit sequence starting at `0001`.
- Instructions are Markdown written in Korean only and are never translated. English/Korean pairs apply only to references, skills and guidance documents.
- The header holds a fixed UUID and a status (`TODO`, `IN_PROGRESS`, `DONE`):

  ```markdown
  # 0001 — <title>

  > UUID: <uuid>
  > Status: TODO
  ```

- UUIDs must be unique across independent working copies. `NNNN` and the log's line order are local order only, not a global number or timeline across branches.
- An instruction is complete only when the user explicitly says so; an agent's reply or the end of a session never counts. On completion set `DONE`, move the file to `instructions/.completed/<UUID>.md`, and append one line to `instructions/completed.log`.
- Log line format: `UUID | summary | datetime with offset`, e.g. `2026-11-16 14:00:00 +0900`.
- Never truncate, rewrite, reorder or renumber the log. On a merge conflict, show it to the user instead of silently dropping history.

### Git

- Track `instructions/` (with `instructions/.completed/` and `instructions/completed.log`), `references/`, `.skills/` and the root guidance files.
- Ignore `.output/`, `.claude/skills/` and `instructions/agent.db`, `instructions/agent.db-wal`, `instructions/agent.db-shm`, `instructions/agent.db-journal`. Never put credentials in tracked files.

### Skills

- Claude Code: copy each skill from `.skills/<id>/` to `.claude/skills/<id>/`, where Claude Code discovers it. Edit `.skills/`, not the copies, and copy again after each change. Copies are not tracked by Git.
- No project skills yet. User-level skills in `~/.claude/skills/` are personal and not part of this repository.

This guidance states policy. It does not enforce file system or command permissions by itself.
