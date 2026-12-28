# Skill Workshop deployment guide

Korean: [DEPLOYMENT_ko.md](DEPLOYMENT_ko.md). The two files are a translation pair: change both together.

This guide shows how to run Skill Workshop from the published container image with `deploy/compose.yaml`. That file runs PostgreSQL, a one-off migration, the application and Caddy for HTTPS, plus an optional worker. Other runtimes, such as Kubernetes, are out of scope. The architecture behind these choices is in [ARCHITECTURE.md](ARCHITECTURE.md). Release notes are in [CHANGELOG.md](../CHANGELOG.md).

Every command below was run against `deploy/compose.yaml` and the `0.1.0` image.

## 1. Requirements

- A Linux host with Docker Engine and the Docker Compose plugin (v2 or later). The image is linux/amd64 only.
- A public DNS name that points to the host, such as `skills.example.com`. Caddy uses it to obtain a certificate.
- Ports 80 and 443 (TCP, and 443/UDP for HTTP/3) free on the host. Caddy is the only container that publishes ports.
- Outbound HTTPS to `ghcr.io` (image pulls) and to the certificate authority.

Do not run this stack on a machine that also runs the repository's development database. Both Compose projects are named `skill-workshop` and both have a `db` service, so they would replace each other's containers. If you must share a machine, pass a different project name with `-p` or `COMPOSE_PROJECT_NAME`.

## 2. Install

1. Get the deployment files from the release you deploy. You need `deploy/compose.yaml`, `deploy/Caddyfile` and `deploy/.env.example`. Taking the whole tag is simplest:

   ```sh
   git clone --depth 1 --branch v0.1.0 https://github.com/zerotymer/skill-workshop.git
   cd skill-workshop
   ```

2. Create `deploy/.env` from the example. It is not tracked by Git; keep it readable only by the operator.

   ```sh
   cp deploy/.env.example deploy/.env
   chmod 600 deploy/.env
   openssl rand -base64 48   # run twice: once for each secret below
   ```

   Then fill in:

   | Variable | Value |
   |---|---|
   | `WORKSHOP_SITE` | The public host name, without a scheme (`skills.example.com`). The origin becomes `https://<WORKSHOP_SITE>`, and the OAuth issuer and token audiences derive from it. |
   | `WORKSHOP_IMAGE` | A release tag, such as `ghcr.io/zerotymer/skill-workshop:0.1.0`. `:main` follows the main branch and is not meant for production. |
   | `DJANGO_SECRET_KEY` | A random value. Changing it later signs every user out. |
   | `POSTGRES_PASSWORD` | A random value. PostgreSQL stores it when the data volume is first created; changing it afterwards needs `ALTER USER` as well. |
   | `WORKER_ENABLED` | `false` unless you run the worker (§5). |

   Compose refuses to start when `WORKSHOP_SITE`, `DJANGO_SECRET_KEY` or `POSTGRES_PASSWORD` is empty. Every variable in `deploy/.env` is also passed to the application containers, so the optional settings listed in the repository's root `.env.example` (OAuth client, hooks, evaluation, limits) go in the same file.

3. Start the stack. Compose starts PostgreSQL first, then the one-off `migrate` service, and starts the application only after the migration succeeds. Caddy starts once the application is healthy.

   ```sh
   docker compose -f deploy/compose.yaml up -d --wait
   docker compose -f deploy/compose.yaml ps -a
   ```

   `migrate` shows `Exited (0)`. The other services are `Up`, and `db` and `app` are `healthy`.

4. Check health through Caddy:

   ```sh
   curl https://skills.example.com/healthz
   # {"status": "ok", "scheme": "https"}
   ```

   `"scheme": "https"` shows that the application trusts Caddy's forwarded headers. See §8 if it says `http`.

The rest of this guide shortens `docker compose -f deploy/compose.yaml` to `dc`:

```sh
alias dc='docker compose -f deploy/compose.yaml'
```

## 3. First administrator and users

There is no self-service sign-up. Create the first administrator in the running application container:

```sh
dc exec app python manage.py createsuperuser
```

Sign in at `https://<WORKSHOP_SITE>/admin/` to add more users. Any signed-in user can create a workspace from `/workspaces/` and becomes its first Owner. Owners then grant roles on the workspace's access page. An administrator account has no special rights inside workspaces. Grants decide access.

For CI or import automation, create a service identity instead of a user. It gets one Reader or Author role and a client-credentials OAuth client. It can never approve or publish.

```sh
dc exec app python manage.py create_service_identity ci-import \
  --workspace <workspace-slug> --granted-by <owner-username>
```

The command prints `client_id` and `client_secret` once. The secret is stored hashed and cannot be shown again. `revoke_service_identity` revokes the identity.

## 4. JWT signing key

Access tokens for `/api` and `/mcp` are signed with an RSA key. By default the application generates a key on first use and stores it in the `keys` volume (`/var/lib/workshop/keys/jwt-signing.pem`). Keep that volume and back it up (§6). If the key is lost or changed, every issued token stops verifying, and clients must sign in again.

To supply your own key instead, pass it as a file. Put the following in `deploy/compose.override.yaml`. Compose reads it automatically only when no `-f` is given, so add `-f deploy/compose.override.yaml` to the `dc` alias. The override covers the services that sign or verify tokens.

```yaml
services:
  app: &jwt-key
    environment:
      JWT_SIGNING_KEY_FILE: /run/secrets/jwt_signing_key
    secrets: [jwt_signing_key]
  worker: *jwt-key
secrets:
  jwt_signing_key:
    file: ./jwt-signing.pem
```

Create the key and hand it to the container user (uid and gid 10001):

```sh
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out deploy/jwt-signing.pem
sudo chown 10001:10001 deploy/jwt-signing.pem
sudo chmod 400 deploy/jwt-signing.pem
```

Outside Swarm mode, Compose bind-mounts the file as it is and ignores `uid`, `gid` and `mode` in the service's `secrets` entry. The host file itself must therefore be readable by uid 10001. Otherwise the application fails with `Permission denied` on the first token or JWKS request. The key must be an unencrypted RSA key of at least 2048 bits. Alternatively, put the PEM text in `JWT_SIGNING_KEY` in `deploy/.env`; literal `\n` sequences are accepted. A key passed either way takes precedence over the generated one.

## 5. Optional features

None of these is needed for the Django + PostgreSQL baseline.

- **Worker.** Set `WORKER_ENABLED=true` in `deploy/.env` and start with the `worker` profile. Edition build requests then only queue jobs, and the worker runs them.

  ```sh
  dc --profile worker up -d --wait
  ```

  Without the worker, edition builds run inside the request. Runtime evaluation and outbound hooks need the worker, and `manage.py check` warns (`jobs.W001`) if they are enabled without it. Pass `--profile worker` to every later `up`, `pull` and `down` as well.
- **Hooks.** `HOOK_OUTBOUND_ENABLED` turns on release webhooks and `HOOK_INBOUND_ENABLED` turns on agent reports at `POST /api/events`. Outbound destinations must be listed as origins in `HOOK_ALLOWED_DESTINATIONS`. The compatibility table is at `/hooks/compatibility`.
- **Runtime evaluation.** `EVALUATION_ENABLED` and `EVALUATION_ALLOWED_IMAGES` run candidates in disposable Docker containers on the worker host. The image contains no Docker CLI, and `deploy/compose.yaml` does not mount the Docker socket. Mounting the socket gives the worker control of the host's Docker daemon, so run evaluations only on a host where that is acceptable.
- **HSTS.** Caddy already redirects HTTP to HTTPS. To add `Strict-Transport-Security`, add a `header` directive in the site block of `deploy/Caddyfile`. Enable it only once the site is served solely over HTTPS: browsers remember it.

## 6. Backup and restore

Package bytes, revisions, editions, users and grants all live in PostgreSQL. A complete backup is therefore two things: a database dump and the JWT signing key. Back up the key from the `keys` volume, or keep your own key file (§4) safe. Caddy's certificates (`caddy-data`) can be issued again and are optional.

**Back up** while the stack runs:

```sh
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > workshop-db.dump
dc exec -T app tar -C /var/lib/workshop -cf - keys > workshop-keys.tar
```

Both files contain secrets: store them encrypted and with restricted access.

**Restore** into an empty stack, on the same host or a new one with the same `deploy/.env`:

```sh
dc down -v                       # only when replacing this host's data: deletes all volumes
dc up -d --wait db
dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error' < workshop-db.dump
dc run --rm --no-deps -T app tar -C /var/lib/workshop -xf - < workshop-keys.tar
dc up -d --wait
```

Restore the dump before the full `up`. The `migrate` service then finds the schema in place and applies only migrations newer than the dump. After a restore, `/o/jwks.json` serves the same key ID (`kid`) as before, so tokens issued before the backup still verify.

## 7. Upgrade and roll back

1. Read the new version's section in `CHANGELOG.md`.
2. Back up (§6).
3. Update the deployment files from the new tag, then set `WORKSHOP_IMAGE` in `deploy/.env` to the new tag.
4. Pull the image, run the migration, and restart:

   ```sh
   dc pull app migrate
   dc run --rm migrate
   dc up -d --wait
   dc ps
   ```

   Migrations never run automatically when the application starts. `up` also runs the `migrate` service before the application, so the explicit `run` step mainly shows migration errors before any container is replaced.

**Roll back** by setting `WORKSHOP_IMAGE` back to the previous tag and running `dc up -d --wait`. This is safe only when the upgrade applied no migrations; `dc run --rm migrate` prints `No migrations to apply.` in that case. Django migrations are not run backwards here. If the upgrade changed the schema, restore the backup taken in step 2 (§6) together with the previous image.

## 8. Troubleshooting

- **Logs:** `dc logs --tail 100 app` (also `migrate`, `caddy`, `worker`). A failed migration leaves `migrate` exited with a non-zero code, and `app` is not started.
- **`/healthz` says `"scheme": "http"`, or sign-in redirects to `http://`:** the application did not trust the forwarded headers. It trusts only Caddy's fixed address `172.30.80.2` (`TRUSTED_PROXIES` in `deploy/compose.yaml`). Do not change the `workshop` network's subnet without updating both.
- **`400 Bad Request` for every page:** the request's host name is not `WORKSHOP_SITE`. `DJANGO_ALLOWED_HOSTS` is derived from it.
- **CSRF failures on forms, or OAuth `invalid issuer` / audience errors:** the origin clients use differs from `https://<WORKSHOP_SITE>`. Both are derived from `WORKSHOP_SITE`.
- **`500` on `/o/jwks.json` or token requests:** see `dc logs app` for `SigningKeyError` (an unreadable or invalid key, §4).
- **Certificate not issued:** check `dc logs caddy`. DNS must point to this host, and ports 80 and 443 must be reachable from the internet.
- **Deployment checks:** `dc exec app python manage.py check --deploy`. It warns about `SECURE_HSTS_SECONDS` (see §5) and `SECURE_SSL_REDIRECT`. The second warning is expected, because Caddy redirects to HTTPS.
