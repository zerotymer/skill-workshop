# Changelog

All notable changes to Skill Workshop are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). The version in `pyproject.toml` must match the
release tag (`vX.Y.Z`); CI refuses to publish an image when they differ.

## [Unreleased]

### Added

- Operator deployment guide, `references/DEPLOYMENT.md` (Korean pair `DEPLOYMENT_ko.md`):
  install from the published image, first administrator, JWT signing key, optional features,
  backup and restore, upgrade and rollback, troubleshooting.

## [0.1.0] - 2026-12-16

First release. It covers milestones M1–M6, backlog items BL-01 to BL-05 and the container
image. Every SPEC §9 acceptance criterion is mapped to tests in `references/ACCEPTANCE.md`.

### Core (Django + PostgreSQL baseline)

- Skill packages: import, mutable drafts, frozen revisions identified by a byte-exact
  `sha256` package digest, publish and rollback as one audited pointer move with an
  expected-current check (409 on conflict), original-file and ZIP downloads that keep bytes
  and line endings.
- Workspaces, roles and grants rechecked on every request; 404 for invisible and 403 for
  forbidden resources; review and approval with separation of duties; new revisions start
  private and going public is a separate audited action.
- Translated summaries, reader editions with their own edition digest, and an offline static
  export.
- OAuth authorization server (Django OAuth Toolkit) issuing JWT access tokens, the REST
  API under `/api`, and remote MCP under `/mcp` with discovery and PKCE sign-in.

### Optional integrations

- BL-01: Caddy reverse proxy; forwarded headers are trusted only from `TRUSTED_PROXIES`.
- BL-02: background worker on a PostgreSQL job table with leases, and runtime evaluation in
  disposable, network-less Docker containers. The worker is optional: without it edition
  builds run inline.
- BL-03 and BL-04: hook authoring with versions, review and dry runs; signed outbound
  delivery of `release.published` and `release.rolled_back` through an outbox; inbound
  `skill.invoked` reports from service identities, with adapter templates and a
  compatibility table.
- BL-05: `npx skills` compatible well-known discovery for public releases.

### Deployment

- Container image `ghcr.io/zerotymer/skill-workshop` (linux/amd64, non-root, static files
  served by WhiteNoise, no secrets inside). `deploy/compose.yaml` runs PostgreSQL, a one-off
  migration, the app, Caddy and an optional worker.
- CI runs lint, the full test suite, proxy and browser end-to-end tests, and an image smoke
  test. It publishes the image only after all of them pass.

### Known limitations

- Images are built for linux/amd64 only.
- Migrations do not run on start. Run the one-off `migrate` service before each upgrade.
- Runtime evaluation needs a Docker daemon on the worker host. The image does not include
  the Docker CLI.
- Gitea import and machine translation are not included.

[Unreleased]: https://github.com/zerotymer/skill-workshop/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/zerotymer/skill-workshop/releases/tag/v0.1.0
