# Skill Workshop minimum architecture

**Draft 0.1 · 2026-11-30** · Implements [`SPEC.md`](SPEC.md). Korean pair: [`ARCHITECTURE_ko.md`](ARCHITECTURE_ko.md).

Scope: the smallest deployment that satisfies SPEC §9 acceptance criteria 1–14. Optional integrations in SPEC §10 (Gitea, machine translation, worker, Caddy, hooks) are out of scope.

## 1. Topology

```
 Browser (session)       REST client / CI (JWT)        MCP client (JWT)
      │                         │                           │
      ▼                         ▼                           ▼
┌──────────────────── one Django project (ASGI) ──────────────────────┐
│ Adapters      web/      api/ (/api, DRF)   mcp/ (/mcp)   oauth/ (/o, /.well-known) │
│                  └──────────────┬───────────────┘                    │
│ Application   services: import · freeze · review · publish/rollback  │
│                         · edition build · visibility · grants        │
│ Authorization access: visible_*() querysets + can(actor, action, obj) │
│ Domain        domain/: manifest digest · path rules · link resolution │
└──────────────────────────────┬───────────────────────────────────────┘
                               ▼
              PostgreSQL (metadata, original bytes, audit history)
```

- Two processes only: Django and PostgreSQL. No Redis, Celery or object storage.
- Long work runs on a background worker (SPEC §10 BL-02, `workshop/jobs`): a PostgreSQL job table, `manage.py run_worker`, renewable leases. Edition builds are the first job kind. With a separate worker (`WORKER_ENABLED`), requests only queue them. Without one, the Django + PostgreSQL baseline, the request runs that one job inline with the same claim and handler, so the worker stays optional (SPEC §9 criterion 1). Evaluations and outbound hooks need a worker; `manage.py check` warns (`jobs.W001`). Runtime evaluations (`workshop/evaluations`) run candidates in disposable Docker containers.
- Adapters stay thin. Web, REST and MCP call the same service functions so permissions and results cannot diverge.

## 2. Modules

| Module | Content | SPEC |
|---|---|---|
| `domain/` | Pure Python with no Django imports: manifest v1 and edition v1 digests, path rules (NFC, `..`, case-fold collisions), ZIP expansion limits, relative Markdown link resolution | §2, §3 |
| `accounts` | User, Workspace, Team, Membership, RoleGrant, GrantEvent; last-Owner protection | §6 |
| `skills` | Skill, Draft, Blob, PackageRevision, RevisionFile, Approval, ReleaseEvent, VisibilityEvent | §3, §5 |
| `editions` | Summary (path, locale, review state), ReaderEdition, renderer, static ZIP export | §4 |
| `access` | `visible_skills(actor)` as the starting point of every query, plus `can()`; the single place that decides 404 vs 403 | §6, §7 |
| `web`, `api`, `mcp`, `oauth` | Adapters that differ only in authentication and call the same services | §7, §8 |

## 3. Data model essentials

- **Blob:** primary key `sha256`, contents in `bytea`. Upload size limits bound the column.
- **Skill name:** globally unique, because SPEC §5 addresses skills as `/skills/{name}`.
- **PackageRevision:** unique `(skill, digest)`, so a revision always resolves through its owning skill; an identical tree reuses the row. RevisionFile has a unique `(revision, path)` constraint.
- **Skill:** holds the `published_revision` pointer. Publish and rollback share one service, in one transaction: `select_for_update`, compare the expected current digest (mismatch → 409), recheck approval and authorization, move the pointer, append a ReleaseEvent.
- **Review:** append-only, bound to one revision and so to its digest. A revision is approved when its latest review approves and that reviewer is not among the revision's contributors.
- **Contributors:** each draft path records everyone who added or changed it, and the draft records who deleted paths. Freezing adds them to the revision, including when an identical tree reuses an existing revision, so editing and reverting still invalidates an approval. Re-importing identical bytes is not an edit.
- **RoleGrant:** one role for one user or team, at workspace or skill scope. Owner grants go only to users at workspace scope, which keeps the last-Owner check simple. GrantEvent records grants, revocations and team membership changes.
- **ReaderEdition:** one current pointer per `(revision, locale)`, switched only after the full export is built and validated. Earlier editions are retained.
- **Public visibility:** a field separate from publication, with an audit event on every change.

## 4. Authentication and authorization

- Web: Django session and CSRF. Private responses carry `Cache-Control: private, no-store`.
- REST and MCP: bearer JWT. The JWT proves identity only; `access` rechecks database grants on every request.
- Django OAuth Toolkit (DOT) needs these changes from its defaults:
  - **JWT issuance.** DOT issues opaque tokens by default. Replace `ACCESS_TOKEN_GENERATOR` with an RS256 JWT generator and serve a JWKS endpoint. `kid` is the RFC 7638 thumbprint.
  - **Audience.** The default `RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR` uses prefix matching and accepts tokens without an audience. Replace it with exact matching that rejects tokens without an audience, so `/api` and `/mcp` tokens stay separate.
  - **Refresh tokens.** `ROTATE_REFRESH_TOKEN` and `REFRESH_TOKEN_REUSE_PROTECTION = True`, plus the RFC 9700 `COMPLIANT_*` settings block.
  - **Discovery.** The RFC 9728 metadata view and the `WWW-Authenticate` challenge on 401 are custom code.

### Signing key

1. Load the RS256 private key (PEM) from `.env`: `JWT_SIGNING_KEY`, or `JWT_SIGNING_KEY_FILE` pointing to a PEM file.
2. If neither is set, generate a key on first start and store it at `.keys/jwt-signing.pem` (mode 0600, created atomically with exclusive create so concurrent workers end up sharing one key). Later starts reuse that file and log a warning that the key was generated automatically.
3. `.env` and `.keys/` are never tracked by Git. Key rotation is documented as a manual procedure: publish old and new keys in JWKS until the old tokens expire.

## 5. REST API

Django REST Framework under `/api`, authenticated only by Bearer JWT (`workshop/api/auth.py`; never the session, never a query-string token). Views call `services` and `access`; serializers do not contain business rules.

As built in M5:
- **Token issuance.** `workshop/oauth/tokens.py` is DOT's `ACCESS_TOKEN_GENERATOR`. DOT settles the RFC 8707 resource only when it saves the token, after generation, so the generator resolves it itself and requires exactly one of `{origin}/api` or `{origin}/mcp` (`invalid_target` otherwise). `REFRESH_TOKEN_GENERATOR` is set explicitly; without it oauthlib would reuse the JWT generator for refresh tokens. `OIDC_ISS_ENDPOINT` pins the RFC 9207 `iss` in authorization responses to the metadata issuer. The token endpoint is wrapped so JSON errors carry `application/json`.
- **Verification.** `workshop/oauth/resource.py` (shared with MCP) checks RS256 signature, issuer, exact audience and expiry, then that the token is still stored (so revocation and refresh-family revocation take effect immediately), then that the subject is an active user. Tokens are stored hashed (RFC 9700 token storage).
- **Order of checks.** No or bad token → 401 with `WWW-Authenticate: Bearer resource_metadata=...`; missing scope → 403 `insufficient_scope`; then policy: 404 for invisible, 403 for forbidden. Anonymous callers may read public content; anything else is 401 for them, whether it exists or not.
- **Scopes.** `skills:read` (reads), `drafts:write` (import, freeze), `reviews:approve`, `releases:publish` (publish, rollback, visibility).
- **Service identities.** A `ServiceIdentity` user never holds Owner, Reviewer or Maintainer powers, and its client-credentials client cannot request `reviews:approve` or `releases:publish`. Client-credentials tokens carry the client's registered user as `sub`. `manage.py create_service_identity` creates the user, its grant and the client.
- **Public visibility.** `PackageRevision.is_public` with append-only `VisibilityEvent`; only ever-published revisions can be made public. Public revisions, their files and their published editions are visible to everyone across web and REST. Release history shown to a caller omits revisions they cannot see and masks invisible previous digests.

## 6. MCP

Streamable HTTP at `/mcp` with three tools: `search_skills` (permission filter applied before pagination), `get_skill` (digest selection and `SKILL.md`), `read_reference`.

**Final (M6):** the official MCP Python SDK (`mcp` 2.3.0, `MCPServer`) serves `/mcp`. `workshop/config/asgi.py` sends `/mcp` to the SDK's Starlette app, the lifespan scope to it as well (it runs the session manager; Django has no lifespan), and everything else to Django. Run with `uvicorn workshop.config.asgi:application`.
- **Auth.** The SDK's bearer middleware calls `WorkshopTokenVerifier`, which wraps the same `workshop/oauth/resource.py` as REST with the MCP audience. `AuthSettings` requires `skills:read` and checks the token resource. The SDK sends 401 (`invalid_token`, `resource_metadata`) and 403 (`insufficient_scope`); the ASGI wrapper adds `scope="skills:read"` to the 401 challenge as in SPEC §8 step 1.
- **Every MCP request needs a token.** MCP has no anonymous mode: a client discovers authorization from the 401. Public revisions are still readable over MCP by any signed-in user, even without grants; anonymous public reads are web and REST only.
- **Any account can get a token.** A default public OAuth client (`settings.PUBLIC_CLIENT_ID`, default `skill-workshop`) always exists: `workshop/oauth/clients.py` creates or updates it after every `migrate`. It uses PKCE, loopback redirects on any port (`127.0.0.1` and `localhost`, RFC 8252) and a consent screen, and may request only `PUBLIC_CLIENT_SCOPES` (default `skills:read`). The token carries the signed-in user's own permissions. `/connect` shows the MCP URL and client ID.
- **Tools** resolve the token subject to a user on each call and read through `workshop/mcp/queries.py` (sync, via `sync_to_async`), so grants are rechecked per call. MCP offers only revisions that are visible and have been published at least once; missing and invisible give the same tool error. Results are typed Pydantic models, so clients get an output schema and structured content. Binary or files over 1 MiB are refused with a pointer to REST.
- **Transport.** Stateless Streamable HTTP (no server-side session state, so several workers work). DNS-rebinding protection allows the hosts from `ALLOWED_HOSTS` and `WORKSHOP_ORIGIN`.

## 7. Reader editions and export

- Markdown through `markdown-it-py` with raw HTML disabled and an allow-list of link schemes. Internal links are rewritten to relative export paths.
- Deterministic output: sorted ZIP entries, fixed timestamps and permissions, sorted JSON metadata. The same input always yields the same `edition_digest`.
- One local CSS file. No JavaScript or CDN.
- Tree layout: `index.html`, `pages/<path>.html` per Markdown or text file, `files/<path>` with original bytes (active types such as HTML, SVG and JavaScript get a `.download` suffix and are linked with `download`), `style.css`, and `edition.json` (package digest, locale, approved summaries with authors and reviewer, renderer version; never the edition digest). The renderer is `workshop/editions/render.py` and has no Django imports.
- `validate_export()` runs on every build: each relative `href`/`src` must resolve inside the tree, only `<a>` may point outside (http, https, mailto), and scripts, frames and event handlers are rejected. A failed build creates no edition, so the current pointer keeps the previous one.
- Two review steps. A Reviewer approves each summary's exact content (a hash of its sections and source file); only approved summaries are rendered, and the rest show the original with a language label. A Reviewer then approves the edition digest, and a Maintainer publishes it to the `(revision, locale)` pointer. Summary writers may approve neither. Copying summaries to a new revision creates unapproved drafts.
- Online, editions are served at `/editions/{digest}/...` with a CSP that allows only the edition's own styles and images; files under `files/` are attachments. Readers see an edition only after it has been published for a revision they can read.

## 8. Development environment

- `uv`, `pytest` with `pytest-django`, `ruff`, and `docker compose` running PostgreSQL only.
- Pin `skills-ref` (SPEC §2). Confirm Python and Django/DOT version support when starting.
- Tests: each SPEC §9 acceptance criterion maps to one integration test. Byte-exact rules such as digests use unit tests with fixed test vectors.

## 9. Milestones (one instruction each)

| Step | Scope | Acceptance criteria |
|---|---|---|
| M1 | Project skeleton, dev environment, `domain` digests and path rules, signing key loading | 2, 3 (domain level) |
| M2 | Import, draft, freeze, publish, rollback, original and ZIP downloads (session) | 2, 3, 6, 7 |
| M3 | Workspaces, roles, grants, `access`, review and approval | 8, 9, 10 |
| M4 | Translated summaries, reader editions, static export | 1, 4, 5 |
| M5 | OAuth and JWT, REST `/api`, public visibility | 11, 13, 14 |
| M6 | MCP `/mcp`, discovery through PKCE end to end | 12 |

## 10. Decisions

| Topic | Decision | State |
|---|---|---|
| REST framework | Django REST Framework | Final |
| MCP implementation | Official MCP Python SDK mounted under ASGI | Final (M6) |
| MCP access | Token holders only; any account can get a read token through the default public client | Final (M6) |
| Signing key | `.env` first; otherwise generate once and persist to `.keys/` | Final |
| Skill names | ASCII `[a-z0-9-]`, 1–64 characters, plus the `skills-ref` rules | Final (M3) |
| Ownership | Owner administers access only; content needs a content role. Owners are users, not teams | Final (M3) |
| Translation review | Two steps: summary content approval, then edition digest approval | Final (M4) |
| Token revocation | Resource servers also require the token to be stored, so revocation is immediate | Final (M5) |
| Service identities | Marked users that never approve, publish or administer; no publish scopes for their clients | Final (M5) |
| Hook authoring (BL-03) | `workshop/hooks`: workspace- or skill-scoped subscriptions with immutable versions (event + handler config), append-only reviews and audit, and a server-side signing secret shown once. Permissions follow the hook's scope (`policy.can_in_scope`): Author edits, a Reviewer who did not write the version approves, a Maintainer activates or disables. Destinations must match the administrator's `HOOK_ALLOWED_DESTINATIONS` origins (checked again at activation). Dry runs return the example envelope, signature preview and errors and open no connection. Events `release.published` and `release.rolled_back`, schema version 1. Delivery is BL-04 | Final (BL-03) |
| Hook delivery and agent events (BL-04) | Each direction has its own switch (`HOOK_OUTBOUND_ENABLED`, `HOOK_INBOUND_ENABLED`), both off by default. **Outbound:** publish/rollback writes a `HookDelivery` (outbox) and its `hook.deliver` job in the release transaction, one event ID per release shared by all subscribers. The worker POSTs the stored body with `Workshop-Signature` (`t=…,v1=…`, one `v1` per valid secret). At send time it re-checks the allow-list, follows no redirects and ignores proxy environment variables. Only 2xx counts. Retries are bounded (`HOOK_DELIVERY_MAX_ATTEMPTS`), the last error is recorded, and a failure never touches the release. A Maintainer can replay with the same event ID and bytes, or rotate the secret (the previous one signs during `HOOK_SECRET_ROTATION_GRACE_SECONDS`). **Inbound:** `POST /api/events` accepts `skill.invoked` only from a service identity with a role on the skill and the `events:write` scope. Workspace, skill and revision must agree and be visible to it. `data` accepts only the client and the observations its adapter supports. Reports are deduplicated by (source, event ID); `revoke_service_identity` revokes. The compatibility table is `workshop/hooks/adapters.py` (`/hooks/compatibility`); unsupported observations show as unavailable. Adapter templates live in `adapters/` (Claude Code PostToolUse/PostToolUseFailure on `Skill`, generic curl) | Final (BL-04) |
| Background worker (BL-02) | PostgreSQL `Job` table with pinned `input_digest`, attempts, status and result; claim with `FOR UPDATE SKIP LOCKED`; leases renewed by a heartbeat thread; only the current lease owner may record a result; expired leases are reclaimed; failures retry with backoff up to `max_attempts`; at most one active job per kind and input. Edition builds re-check the pinned inputs and the requester's permission when they run. Runtime evaluation is the second job kind (row below) | Final (BL-02, worker part) |
| Runtime evaluation (BL-02) | `workshop/evaluations`, off unless `EVALUATION_ENABLED`. A Maintainer of the scope defines profiles: an image from the operator's `EVALUATION_ALLOWED_IMAGES`, a command, a timeout and a memory limit. Profiles are never edited, only disabled and replaced. Authors, Reviewers and Maintainers request an `evaluation.run` job pinned to the revision digest and the profile spec. The worker re-checks feature, permission, profile, image and pinned inputs, then runs the package in a disposable Docker container (`DockerRunner`): no network, read-only root and `/skill` mount, all capabilities dropped, no-new-privileges, uid 65534, memory/PID/CPU limits, tmpfs `/tmp`, `--pull never`, and no Workshop credentials in the environment. Containers carry a job label, and a worker that takes over a job removes earlier containers first. Output is capped; a final `WORKSHOP_RESULT {json}` line is the result. The outcome is the job result, so one terminal result. Evaluations never touch release pointers or gate publishing | Final (BL-02) |
| `npx skills` (BL-05) | Well-known discovery v0.2.0 at `/.well-known/agent-skills/index.json` and `/skills/{name}/...`, anonymous public releases only. Entries point to a flat `skill.zip` (`SKILL.md` at the root, as the CLI requires); `package.zip` keeps its root directory. Both archives are stored once per revision (`PackageArchive`), so index digests always match the bytes served. Tested end to end with `skills@1.9.1` | Final (BL-05) |
| Reverse proxy (BL-01) | Caddy terminates HTTPS; the app trusts `X-Forwarded-Proto/For` only from `TRUSTED_PROXIES` (applied once at the ASGI root), never uses `X-Forwarded-Host`, and builds external URLs only from `WORKSHOP_ORIGIN`. `flush_interval -1`, no compression, for MCP streams | Final (BL-01) |
| Container image (0015) | One `Dockerfile` image (linux/amd64, non-root uid 10001) runs the app (`uvicorn --no-proxy-headers`); the worker is the same image with `python manage.py run_worker`. Static files are served by the app through WhiteNoise: `collectstatic` runs at build time and `STATIC_MANIFEST` turns on hashed, compressed, forever-cacheable names. No secrets in the image; migrations are a one-off `migrate` command, not run at start. `deploy/compose.yaml` adds PostgreSQL, the migration, Caddy (the only trusted proxy, at a fixed address) and the optional worker profile; the image has no Docker CLI and the example mounts no Docker socket, so runtime evaluation needs a worker on a Docker host. CI builds and smoke-tests the image (`deploy/smoke-test.sh`) on every run and pushes to `ghcr.io/zerotymer/skill-workshop` on `main` (`main`, `sha-…`) and `v*` tags (`X.Y.Z`, `X.Y`, `latest`) after lint, test and e2e pass | Final (0015) |
| Operations (0017) | `references/DEPLOYMENT.md` (pair `_ko`) is the operator guide for `deploy/compose.yaml`. Production pins a release tag, never `:main`. A complete backup is a PostgreSQL dump plus the JWT signing key (package bytes live in the database); Caddy certificates can be issued again. Upgrades run the one-off `migrate` before replacing containers; rolling back across a migration means restoring the backup, never running migrations backwards. A supplied key file must be owned by uid 10001, because Compose ignores secret `uid`/`gid`/`mode` outside Swarm | Final (0017) |
| Redirect URI schemes | `http` and `https` both allowed; HTTPS is enforced by the reverse proxy layer (BL-01), not the application. Loopback ports follow RFC 8252 | Final (M5) |
