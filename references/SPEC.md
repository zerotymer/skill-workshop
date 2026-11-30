# Skill Workshop service specification

**Draft 0.4 · 2026-11-30**

A maintainer publishes a complete Agent Skills package. An agent can install an exact revision, and a reader can open a translated summary, consult the original references, or download an offline HTML guide for that same revision. The initial deployment requires one Django application and PostgreSQL.

## 1. Layers and ownership

| Layer | Responsibility | Implementation |
|---|---|---|
| Presentation | Catalog, draft editor, file tree, source/summary toggle, version history and static export | Django views/templates and HTTP API |
| Application | Import, validate, freeze revision, review, publish, roll back and export | Django services shared by web and API |
| Domain | Skill identity, immutable package revision, publication pointer and document edition | Python rules independent of HTTP, Git and model providers |
| Persistence | Original file bytes, manifests, summaries, generated pages, grants and publication history | PostgreSQL transactions and unique constraints |
| Integration (optional) | Git review/sync, automatic translation, runtime evaluation and HTTPS ingress | Gitea, translation provider, isolated worker and reverse proxy |

## 2. Agent package and references

The canonical entry point is `<name>/SKILL.md` (singular). Validate official frontmatter and directory naming using a pinned `skills-ref` version. Import and export the directory as a ZIP preserving relative paths and original bytes, including optional `references/`, `scripts/`, `assets/` and other regular files. A minimal package containing only `SKILL.md` is valid.

List every bundled reference with path, size and download link. Render Markdown and plain text for readers. Offer other formats as original downloads. Resolve local Markdown links relative to the referring file and flag missing targets before publication. External links remain links. Reject absolute paths, traversal, links to filesystem entries, duplicate or ambiguous paths and archives over configured expanded-size/file-count limits. Import and rendering never execute bundled scripts.

## 3. Immutable versions and release history

Use `sha256:<lowercase hex>` as the package revision ID. For manifest format v1, start with the UTF-8 bytes of `skill-package-v1` followed by one zero byte. For each regular file, sorted by unsigned UTF-8 path bytes, append its package-root-relative path bytes, one zero byte, and the raw 32-byte SHA-256 of its original contents. Hash this byte stream with SHA-256. Paths use `/`, must already be NFC UTF-8, and contain no NUL, empty, `.` or `..` segments. Reject case-fold collisions. Ignore empty directories, archive order, permissions and timestamps. Preserve file contents including line endings.

A changed reference, script, asset or path creates a new revision. The same tree uploaded twice reuses the revision. A draft may change freely. Review and publish target a frozen digest. In one transaction verify the expected current revision, move the published pointer and append an audit event with actor, time and old/new digests. A conflicting publish returns 409. Rollback uses the same operation with a historical digest. Git commit IDs are optional provenance.

## 4. Translated summaries and static HTML

Each package revision may have reader editions by locale. Start with Korean (`ko`), preserving the original language. For `SKILL.md`, summarize purpose, when to use it, prerequisites and expected output. Each reference has its own source link and can have a summary. Record source digest, path, locale, author or generator, and review state. Manual authoring works in the minimum deployment. Machine translation is optional and starts as a draft. If a translation is missing, display the original with an explicit language label. A new package revision requires review before a prior summary can be attached to it.

Build the reader edition as static files: `index.html`, reference pages, original downloadable files and local styles. Include package digest, locale, review state and a navigable reference index. Rewrite internal links to relative export paths. Escape raw HTML, sanitize links, and treat active attachments as downloads. The ZIP opens from disk without Django, JavaScript or a CDN. Apply the same read permission to online pages, exports and raw files. A downloaded copy remains readable offline.

Give the static file tree its own `edition_digest` using the section 3 algorithm with prefix `skill-edition-v1`. Include a deterministic metadata file with source digest, locale, approved summary content and renderer version. Exclude the edition digest itself from the tree and put it in the download URL or filename. Correcting a translation or changing the renderer creates a new edition independently of the installed package. Build and validate the full export before switching the current edition pointer. Failed regeneration leaves the prior edition available.

## 5. Storage and delivery contract

PostgreSQL owns `Skill`, `Draft`, `PackageRevision`, `RevisionFile`, `Blob`, `ReaderEdition` and `ReleaseEvent`. Deduplicate blobs by file SHA-256 and enforce unique `(revision, path)` entries. Each edition belongs to one package revision and locale. Retain published revisions and editions for pinned links. Readers access published versions, authors edit drafts, and maintainers publish or roll back. Optional Gitea imports pass through the same validation and publish flow.

| Read endpoint | Result |
|---|---|
| `GET /skills/{name}` | Current release, language choices, source and history |
| `GET /skills/{name}/versions/{digest}/manifest` | Paths, sizes and SHA-256 values for verification |
| `GET /skills/{name}/versions/{digest}/package.zip` | Installable package with its root directory |
| `GET /skills/{name}/versions/{digest}/files/{path}` | Original file bytes, including references |
| `GET /editions/{edition_digest}/index.html` or `/editions/{edition_digest}/export.zip` | Immutable online or offline reader edition |

## 6. Authentication and authorization

Use Django accounts and sessions for people. Assign roles to a user or team within a workspace or a single skill. A workspace grant covers its skills. A skill grant covers only that skill. Effective permissions are the union of applicable grants. New workspaces are private. Only authorized workspaces and skills appear in search, counts and history. A user can hold multiple roles.

| Operation | Reader | Author | Reviewer | Maintainer |
|---|---|---|---|---|
| Read published versions and download packages, references and reader editions | Yes | Yes | Yes | Yes |
| View drafts and frozen review candidates | — | Yes | Yes | Yes |
| Create or edit drafts, import files, edit translations and submit for review | — | Yes | — | — |
| Approve or request changes on a frozen revision or translated edition | — | — | Yes | — |
| Publish an approved revision or edition, or roll back to a previously published version | — | — | — | Yes |

Only workspace-level Authors may create skills. Workspace Owners manage memberships and scoped role grants. Ownership alone grants administration of access. Content actions use the roles above. Record grant changes with actor, subject, scope, role and time. Prevent removal of the last workspace Owner.

Approval binds to the exact package or reader-edition digest. Freeze and render a candidate before review. Under the proposed default, a contributor cannot approve a candidate they edited, even when they also hold Reviewer. A content change creates a new candidate requiring approval. A Maintainer publishes only the approved digest, with authorization and approval rechecked in the release transaction. Rollback records a new release event.

Apply access checks in Django for every list, detail and download request, including digest URLs, nested HTML assets, manifests and direct reference downloads. Resolve editions through the owning skill and its publication state. Blob deduplication never grants access through another skill. Protected requests require authentication as defined in section 7. Return 404 for resources outside the caller’s visibility and 403 for a forbidden action on a visible resource. Serve private content through an authenticated route and prevent shared caching. Revocation applies to subsequent requests, including old digest links. Previously exported offline files remain with the recipient.

Optional integrations use revocable service identities scoped to the necessary operation and skill. A Gitea import may submit a draft. An evaluation worker may read its assigned candidate and submit its result. Neither identity may approve or publish. Agent tool permissions during execution are configured separately by the evaluation environment.

## 7. Interfaces and visibility

| Interface | Initial scope | Authentication for private content |
|---|---|---|
| Web | Catalog, editing, review, publication and reader editions | Django session cookie. State-changing requests require CSRF protection. |
| REST | Register drafts, review and publish within the caller's role, query revisions, download files and archives | Bearer JWT on every protected request |
| Remote MCP at `/mcp` | Search accessible published skills, select a digest, read instructions and individual references over Streamable HTTP | Bearer JWT on every protected request |
| GraphQL | Optional future query interface | If enabled, apply the same resource checks as REST to every resolved object. |

Django adapters call the same application services and enforce the same object visibility. Browser links in section 5 use session authentication. REST exposes corresponding read routes beneath `/api` and accepts bearer credentials. A Maintainer may explicitly make a published revision public or withdraw that visibility. Record this as an audited change independent of publication. Each new revision starts private. Anonymous reads include the explicitly public revision, its references and published reader editions only. Catalog and MCP search filter results before pagination and counts. Login, OAuth discovery and public verification keys are accessible before authentication.

## 8. Authorization server discovery and token issuance

Deploy the OAuth authorization server and the REST/MCP resource servers in the same Django application. PostgreSQL holds client registrations, grants, consent and refresh-token state. Django OAuth Toolkit is the proposed protocol implementation. Verify discovery, resource binding and signed access tokens in integration tests. Initially pre-register supported clients and redirect URIs. Desktop and interactive CLI clients are public clients using PKCE without embedded secrets. Client ID Metadata Documents are a future option for unmanaged clients.

| Step | HTTP contract (example origin `https://skills.example.com`) |
|---|---|
| 1. Discover protected resource | A protected MCP request without a valid token returns `401` with `WWW-Authenticate: Bearer resource_metadata="https://skills.example.com/.well-known/oauth-protected-resource/mcp", scope="skills:read"`. |
| 2. Discover issuer | The metadata advertises `resource=https://skills.example.com/mcp` and the issuer in `authorization_servers`. Fetch its `/.well-known/oauth-authorization-server`, validate the issuer and discover authorization, token and JWKS endpoints and PKCE S256 support. |
| 3. Authorize | Open the authorization endpoint in the browser with client ID, registered redirect URI, state, requested scope, PKCE S256 challenge and target resource. The user signs in and grants access. Return a one-time authorization code to the registered callback. |
| 4. Exchange | The client validates state and the returned issuer when supplied. Send the code, verifier, client ID, redirect URI and the same resource to the token endpoint. Reject reused codes, invalid verifiers or mismatched bindings. |
| 5. Access | Retry the protected request over HTTPS with `Authorization: Bearer <access_token>`. Validate the signature with the configured issuer’s key, allowed algorithm, issuer, audience and expiry. Enforce both token scope and the subject’s current database grants. |

Issue asymmetrically signed JWT access tokens with an initial lifetime of 10 minutes. Use distinct resource URIs and audiences for REST (`/api`) and MCP (`/mcp`), with the full HTTPS URI as the audience value. Request only scopes needed for the operation, e.g. `skills:read`, `drafts:write`, `reviews:approve`, `releases:publish`. Issue rotating refresh tokens only for interactive clients needing persistent access. Reject reuse of a rotated token and revoke its active token family. Confidential CI clients authenticate at the token endpoint using Client Credentials and request a fresh access token upon expiry. Their permissions are limited to their assigned service identity.

Missing, expired or invalid credentials return `401` on protected APIs. An otherwise valid token lacking the operation scope receives `403` with a Bearer `insufficient_scope` challenge. For callers with the operation scope, apply section 6 object visibility and role checks. Protected Web navigation may redirect to login.

## 9. Acceptance criteria

1. With Django and PostgreSQL alone, publish a package with two nested references, add a Korean summary and download both exports.
2. Unpack and re-import the agent ZIP. Each source file matches byte for byte and the package digest is identical.
3. Modify only one reference. A new package digest is issued, and the previous digest still returns the original reference.
4. Correct only a Korean summary. The agent digest is identical, the edition digest changes, and both HTML editions remain addressable.
5. Disconnect the network and open the HTML export. Its index, summary, both reference pages and original downloads work through relative links.
6. Submit a package with a missing local document or path traversal. Publication fails and the current release stays available. Concurrent publishers cannot overwrite a newer release silently.
7. Roll back and verify that the catalog, agent download and available reader editions resolve to the restored package revision.
8. A Reader cannot see drafts or access a private skill by guessing a manifest, file, edition asset or archive URL. Removing the last applicable read grant denies the next request to a historical link.
9. An Author who also holds Reviewer cannot approve their own edit. Approval of digest A cannot publish changed digest B. A scoped import identity cannot publish.
10. A skill-scoped grant reveals only the designated skill. Revoking a team role removes access unless another applicable grant still permits it.
11. Publishing alone preserves private visibility. After explicit public release, anonymous users can read that revision and its files across supported interfaces. Withdrawal closes online access to the content for anonymous users, including pinned links.
12. Starting with only the MCP URL and a registered client ID, discover the issuer, authorize with PKCE, obtain an MCP-bound token and read a reference. A wrong verifier or changed resource fails exchange. An expired or REST-only token fails at MCP.
13. A scope-limited token cannot approve or publish. Removing a subject’s last applicable role denies its next protected request even with an unexpired JWT. Browser downloads still work with a valid session and read access.
14. Interactive refresh rotates tokens and detects reuse. A CI client can obtain a new token without user interaction and cannot exceed its service grant.

## 10. Backlog

These optional increments can be delivered independently of the Django + PostgreSQL baseline. Each row gives the trigger and the test for accepting the increment.

| ID | Layer or capability | When and what to add | Acceptance |
|---|---|---|---|
| BL-01 | Ingress · reverse proxy | When sharing an HTTPS entry point, route Web, REST, MCP and OAuth discovery through the existing Caddy. Configure the external origin explicitly and trust forwarded headers only from the designated proxy. | From the external URL, a client discovers the expected issuer and audience, completes PKCE and reads an MCP response stream without unintended buffering. Private downloads still require authorization. |
| BL-02 | Execution · background worker | When enabling runtime evaluations or moving long jobs out of the HTTP request, use a separate worker and a PostgreSQL job table. Pin the input digest, claim work with a renewable lease, and record attempt count, status and result. Run candidate code in a disposable environment with only job-scoped credentials. | Stop the worker during a job. A replacement reclaims it after lease expiry. Only one terminal result is accepted for the job, and no release pointer changes. |
| BL-03 | Extensions · hook authoring | Allow an Author to define a workspace- or skill-scoped subscription, select a supported event, provide a handler configuration and test it with a fixture. Version the definition and allow a Maintainer to activate or disable a reviewed version. Store subscriptions and credentials outside the installable package. | A dry run returns the example payload and validation errors without contacting a live destination. Changing or disabling a hook preserves the package digest. |
| BL-04 | Integrations · hook support | Start with outbound Workshop events and inbound agent observations. Publish a compatibility table per adapter showing supported events, payload schema version and required permission. Enable each direction independently. | One release reaches its subscribed handler; one supported agent invocation appears against the correct skill revision. Duplicate delivery produces one logical event. Unsupported observations are displayed as unavailable. |
| BL-05 | Distribution · `npx skills` compatibility | After public visibility (M5), when agents should install skills with the `skills` CLI (vercel-labs/skills) from this repository server. Serve a well-known discovery index (v0.2.0, `/.well-known/agent-skills/index.json`) at the site root and scoped under `/skills/{name}`, listing only anonymously readable published revisions as `type: archive` entries. The CLI requires `SKILL.md` at the archive root, so entries point to a flat `skill.zip` per revision rather than the rooted `package.zip`. The entry `digest` is the SHA-256 of the exact archive bytes served, which differs from the package digest; serve the index and archive from the same stored bytes. New skill names are already restricted to `[a-z0-9-]` (1–64 characters, no leading, trailing or double hyphens) since M3. Keep packages within the CLI's download and extraction limits or warn the author. Private skills stay out of the index: the CLI sends no credentials to generic HTTPS servers, so private installs use a downloaded ZIP and a local path. | `npx skills add https://<host>` lists the public skills and `npx skills add https://<host>/skills/{name}` installs one, both in an end-to-end test against a local server with a pinned CLI version. The installed tree matches the revision byte for byte. A private, withdrawn or unpublished revision never appears in either index, and a changed archive causes a digest mismatch rather than a silent install. |

### Hook contract

- **Workshop → integration.** Initial events are `release.published` and `release.rolled_back`. Write an outbox record in the release transaction. After commit, a worker delivers a signed HTTPS webhook to an administrator-approved destination. Include a timestamp, keep the signing secret server-side and support key rotation. Delivery uses bounded retries and records the last error for authorized replay. Keep the same event ID on replay. A delivery failure leaves a committed release available.
- **Agent → Workshop.** Supply an adapter template, a sample payload and a local fixture test for each supported client. An administrator explicitly enables the hook in that client. The adapter submits `skill.invoked` using a revocable, scoped service identity. Workshop checks the target workspace, skill and revision. Only report observations available from the client. Exclude prompt text, file contents and credentials.
- **Common envelope.** Require `event_id`, `event_type`, `schema_version`, `occurred_at`, `workspace_id`, `skill_id` and `package_digest`. Consumers deduplicate by source and event ID. Workshop hooks are a service extension. Agent hook installation and event names are mapped per client.

## Sources

The upstream specification governs the installed package. The digest scheme, reader editions and storage model are Workshop design choices. Uber’s workflow informs review and optional execution evaluation.

- [Agent Skills specification](https://agentskills.io/specification)
- [Official repository and reference validator](https://github.com/agentskills/agentskills)
- [Uber Engineering — Skill Workshop](https://www.uber.com/us/en/blog/optimizing-ubers-agent-skills/)
- [MCP authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)
- [RFC 9728 · Protected resource metadata](https://www.rfc-editor.org/rfc/rfc9728)
- [RFC 9068 · JWT access tokens](https://www.rfc-editor.org/rfc/rfc9068)
- [RFC 9700 · OAuth security](https://www.rfc-editor.org/rfc/rfc9700)
- [Django OAuth Toolkit](https://django-oauth-toolkit.readthedocs.io/en/latest/)
