# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project state

Skill Workshop is a service for publishing, versioning, translating and distributing Agent Skills packages. Implementation follows the milestones in the architecture document; M1 (project skeleton and `workshop/domain/`) is the starting point. The design lives in `references/SPEC.md` (English) and `references/SPEC_ko.md` (Korean). They are a translation pair: change both together. Read the relevant SPEC section before designing or implementing anything. `references/ARCHITECTURE.md` (Korean pair `ARCHITECTURE_ko.md`) records the chosen minimum architecture, module boundaries, milestones and decisions; follow it, and update both files when a decision changes.

Stack (SPEC §1, §8): one Django application (`workshop/`, run under ASGI) plus PostgreSQL as the minimum deployment, and Django OAuth Toolkit for the authorization server. Gitea, machine translation, a background worker and a Caddy reverse proxy are optional integrations (SPEC §10 backlog) and must not become baseline requirements.

## Architecture invariants

These rules span several SPEC sections and are easy to break in isolation:

- **Layering.** Web views, the REST API (`/api`) and remote MCP (`/mcp`) are thin adapters over the same Django application services. Domain rules (identity, immutable revisions, publication pointer, editions) stay independent of HTTP, Git and model providers.
- **Two independent digests.** The package revision ID (`sha256:…`, prefix `skill-package-v1`) covers only the installable package. The reader edition digest (prefix `skill-edition-v1`) covers the static HTML export. Changing a translation or the renderer changes only the edition digest, never the package digest. Both use the byte-exact manifest algorithm in SPEC §3.
- **Immutability and publish.** Drafts are mutable. Review, approval and publish bind to a frozen digest. Publish and rollback are the same transactional pointer move with an expected-current check (conflict → 409) and an appended audit event.
- **Original bytes are preserved.** Import/export keeps file contents and line endings byte for byte. Bundled scripts are never executed during import or rendering.
- **Access control.** Check access on every list, detail and download, including digest URLs, edition assets and manifests. Return 404 for resources the caller cannot see and 403 for forbidden actions on visible ones. Blob deduplication never grants cross-skill access. Database grants are rechecked on every request, even with an unexpired JWT. New revisions start private. Making one public is a separate audited action.
- **Separation of duties.** An editor of a candidate cannot approve it. Service identities (Gitea import, evaluation worker) can never approve or publish.

SPEC §9 lists the acceptance criteria that any implementation must satisfy. `references/ACCEPTANCE.md` (Korean pair `ACCEPTANCE_ko.md`) maps every clause to the tests that prove it; when you change or move such a test, update both tables (`tests/acceptance/test_traceability.py` fails on citations of missing tests).

## Development commands

Python 3.14 managed with `uv`. Copy `.env.example` to `.env` first; settings read everything from the environment or `.env`.

- `docker compose up -d --wait`: start the development PostgreSQL (the only service in `compose.yaml`).
- `uv run python manage.py migrate`, `uv run python manage.py check`
- `uv run uvicorn --no-proxy-headers workshop.config.asgi:application`: run the app. Use this, not `runserver`, to get `/mcp` (the ASGI entry point routes `/mcp` to the MCP SDK app). Keep `--no-proxy-headers`: forwarded headers are trusted only through `TRUSTED_PROXIES`, applied in `workshop/config/asgi.py`.
- Behind Caddy (BL-01): see `deploy/Caddyfile`; set `WORKSHOP_ORIGIN` to the external https origin and `TRUSTED_PROXIES` to Caddy's address. `/healthz` reports the scheme the app sees. `-m proxy` tests run a real Caddy and uvicorn and are skipped without `caddy`.
- `-m cli` tests drive the pinned `skills@1.9.1` CLI through `npx` against uvicorn (BL-05; skipped without `npx`, telemetry always disabled). Discovery entries must point to the flat `skill.zip`: the CLI ignores archives without a root `SKILL.md`.
- `uv run python manage.py run_worker`: the background worker (BL-02). The worker is optional. With `WORKER_ENABLED=true`, requests only queue edition builds. Without it (the Django + PostgreSQL baseline), the build request runs its own job inline through `workshop.jobs.worker.run_inline`. Runtime evaluation and outbound hooks need a worker (`manage.py check` warns, `jobs.W001`). `--once` processes one job. In tests, `workshop.jobs.worker.run_pending()` runs queued jobs in-process.
- Runtime evaluation (BL-02, `workshop/evaluations`) runs candidates in disposable Docker containers on the worker host; enable with `EVALUATION_ENABLED` and allow images with `EVALUATION_ALLOWED_IMAGES`. `-m docker` tests need a Docker daemon and pull `busybox:1.37` once; they are skipped otherwise. In other tests, `workshop.evaluations.runner.set_runner()` installs a fake runner.
- `uv run pytest`: all tests (integration tests need the compose PostgreSQL running). Single test: `uv run pytest tests/domain/test_digest.py::test_digests_match_fixed_vectors`.
- `uv run ruff check` and `uv run ruff format`
- CI (`.github/workflows/ci.yml`) runs on pull requests, pushes to `main` and `v*` tags. Its jobs are `lint`, `test` (full suite with PostgreSQL 18, including `cli` and `docker`), `e2e` (`proxy` and `browser` with Caddy and Chromium; a skipped e2e test fails the job) and `image` (builds the `Dockerfile` and runs `deploy/smoke-test.sh`; on pushes, after the other three pass, publishes to `ghcr.io/zerotymer/skill-workshop`).
- Container image: `docker build -t skill-workshop .` then `bash deploy/smoke-test.sh` (or `IMAGE=<tag> bash deploy/smoke-test.sh` for an existing image). `deploy/compose.yaml` with `deploy/.env` (from `deploy/.env.example`) runs PostgreSQL, a one-off `migrate`, the app and Caddy; `--profile worker` adds the worker. Static files are served by WhiteNoise; `STATIC_MANIFEST=true` (set in the image) needs `collectstatic` first, so development and tests leave it off. The root `compose.yaml` stays the development database only. Operators follow `references/DEPLOYMENT.md` (pair `_ko`): install, first admin, JWT key, backup/restore and upgrades; keep its commands working when `deploy/` or the `Dockerfile` changes.
- Releases: set `version` in `pyproject.toml`, move the `[Unreleased]` notes in `CHANGELOG.md` under the new version, merge that PR, then push a `vX.Y.Z` tag on `main`. The `image` job fails if the tag and `pyproject.toml` differ, and otherwise publishes `X.Y.Z`, `X.Y` and `latest`. Create the GitHub release from that `CHANGELOG.md` section. Pushing a tag and creating a release are public, so ask first.
- Browser tests (`-m browser`, Playwright Chromium) are skipped until `uv run playwright install chromium` has run once; screenshots go to `.output/browser/`. Korean text needs a CJK font on the host (e.g. `fonts-noto-cjk`) to look right in screenshots; the assertions do not depend on it.

`workshop/domain/` must not import Django. Adapters resolve skills, revisions and workspaces only through `workshop/access/policy.py` (`get_visible_*` raises `NotVisible` → 404, `require` raises `Forbidden` → 403) and call the services in `workshop/skills/services.py` and `workshop/access/services.py`, which check permissions again. Grants are read from the database on every call; never cache them on the user or session. REST and MCP verify tokens only through `workshop/oauth/resource.py`; set `WORKSHOP_ORIGIN` to the external origin, since the issuer and token audiences derive from it. `manage.py create_service_identity` sets up a CI/import client; the default public client for MCP/CLI sign-in is created by `migrate` (`workshop/oauth/clients.py`), not by hand. Hook definitions (BL-03) live in `workshop/hooks`; outbound destinations must be listed in `HOOK_ALLOWED_DESTINATIONS`, and dry runs must never open a connection (tests block sockets). Delivery (BL-04) is written to the outbox in the release transaction (`workshop/hooks/delivery.py`) and sent only by the worker; agent reports arrive at `POST /api/events` (`workshop/hooks/observations.py`) from service identities only. `HOOK_OUTBOUND_ENABLED` and `HOOK_INBOUND_ENABLED` switch the two directions separately. When an adapter in `adapters/` changes, update the compatibility table in `workshop/hooks/adapters.py` with it; the Claude Code adapter must stay standard-library only. Package archives and edition exports both come from `workshop.domain.archive.write_zip`, and edition HTML only from `workshop/editions/render.py`, which must keep passing `validate_export()`. The fixed digest vectors in `tests/domain/test_digest.py` must never be regenerated to make a test pass: a change there changes every revision ID. The JWT signing key comes from `JWT_SIGNING_KEY` or `JWT_SIGNING_KEY_FILE`; without either, `workshop/oauth/keys.py` generates one into `.keys/` on first use.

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
- Ignore `.output/`, `.claude/skills/`, `.env`, `.keys/`, `.venv/`, caches and `instructions/agent.db`, `instructions/agent.db-wal`, `instructions/agent.db-shm`, `instructions/agent.db-journal`. Never put credentials in tracked files.

### Skills

- Claude Code: copy each skill from `.skills/<id>/` to `.claude/skills/<id>/`, where Claude Code discovers it. Edit `.skills/`, not the copies, and copy again after each change. Copies are not tracked by Git.
- No project skills yet. User-level skills in `~/.claude/skills/` are personal and not part of this repository.

This guidance states policy. It does not enforce file system or command permissions by itself.
