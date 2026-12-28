# Skill Workshop 배포 가이드

영어: [DEPLOYMENT.md](DEPLOYMENT.md). 두 파일은 번역 쌍이므로 함께 고친다.

이 가이드는 공개된 컨테이너 이미지를 `deploy/compose.yaml`로 실행하는 방법을 다룬다. 이 파일은 PostgreSQL, 일회성 마이그레이션, 애플리케이션, HTTPS를 맡는 Caddy를 띄우고, 워커를 선택해서 더한다. 쿠버네티스 같은 다른 실행 환경은 다루지 않는다. 이렇게 고른 이유는 [ARCHITECTURE_ko.md](ARCHITECTURE_ko.md)에, 릴리스 노트는 [CHANGELOG.md](../CHANGELOG.md)에 있다.

아래 명령은 모두 `deploy/compose.yaml`과 `0.1.0` 이미지로 실행해 확인했다.

## 1. 요구 사항

- Docker Engine과 Docker Compose 플러그인(v2 이상)이 있는 Linux 호스트. 이미지는 linux/amd64만 있다.
- 호스트를 가리키는 공개 DNS 이름(예: `skills.example.com`). Caddy가 이 이름으로 인증서를 받는다.
- 호스트의 80, 443 포트(TCP, HTTP/3용 443/UDP). 포트를 여는 컨테이너는 Caddy 하나뿐이다.
- `ghcr.io`(이미지 받기)와 인증 기관으로 나가는 HTTPS.

저장소의 개발용 데이터베이스를 돌리는 머신에서 이 스택을 실행하지 않는다. 두 Compose 프로젝트 이름이 모두 `skill-workshop`이고 둘 다 `db` 서비스가 있어서, 서로의 컨테이너를 바꿔 버린다. 꼭 한 머신을 써야 한다면 `-p`나 `COMPOSE_PROJECT_NAME`으로 다른 프로젝트 이름을 준다.

## 2. 설치

1. 배포할 릴리스에서 배포 파일을 가져온다. `deploy/compose.yaml`, `deploy/Caddyfile`, `deploy/.env.example`이 필요하다. 태그 전체를 받는 것이 가장 간단하다.

   ```sh
   git clone --depth 1 --branch v0.1.0 https://github.com/zerotymer/skill-workshop.git
   cd skill-workshop
   ```

2. 예시에서 `deploy/.env`를 만든다. 이 파일은 Git이 추적하지 않는다. 운영자만 읽을 수 있게 둔다.

   ```sh
   cp deploy/.env.example deploy/.env
   chmod 600 deploy/.env
   openssl rand -base64 48   # 아래 비밀값마다 한 번씩, 두 번 실행
   ```

   그다음 값을 채운다.

   | 변수 | 값 |
   |---|---|
   | `WORKSHOP_SITE` | 스킴 없는 공개 호스트 이름(`skills.example.com`). 오리진은 `https://<WORKSHOP_SITE>`가 되고, OAuth 발급자와 토큰 대상(audience)이 여기서 나온다. |
   | `WORKSHOP_IMAGE` | 릴리스 태그(예: `ghcr.io/zerotymer/skill-workshop:0.1.0`). `:main`은 main 브랜치를 따라가므로 운영용이 아니다. |
   | `DJANGO_SECRET_KEY` | 무작위 값. 나중에 바꾸면 모든 사용자가 로그아웃된다. |
   | `POSTGRES_PASSWORD` | 무작위 값. PostgreSQL은 데이터 볼륨을 처음 만들 때 이 값을 저장한다. 그 뒤에 바꾸려면 `ALTER USER`도 해야 한다. |
   | `WORKER_ENABLED` | 워커를 돌리지 않으면 `false`(§5). |

   `WORKSHOP_SITE`, `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD` 중 하나라도 비어 있으면 Compose가 시작을 거부한다. `deploy/.env`의 변수는 모두 애플리케이션 컨테이너에도 전달된다. 그래서 저장소 루트 `.env.example`에 있는 선택 설정(OAuth 클라이언트, 훅, 평가, 한도)도 같은 파일에 넣는다.

3. 스택을 시작한다. Compose는 PostgreSQL을 먼저 띄우고 일회성 `migrate` 서비스를 실행한 뒤, 마이그레이션이 성공해야 애플리케이션을 시작한다. Caddy는 애플리케이션이 정상이 된 뒤에 시작한다.

   ```sh
   docker compose -f deploy/compose.yaml up -d --wait
   docker compose -f deploy/compose.yaml ps -a
   ```

   `migrate`는 `Exited (0)`으로 보인다. 나머지 서비스는 `Up`이고, `db`와 `app`은 `healthy`다.

4. Caddy를 거쳐 상태를 확인한다.

   ```sh
   curl https://skills.example.com/healthz
   # {"status": "ok", "scheme": "https"}
   ```

   `"scheme": "https"`는 애플리케이션이 Caddy가 전달한 헤더를 믿는다는 뜻이다. `http`로 나오면 §8을 본다.

이 가이드의 나머지 부분에서는 `docker compose -f deploy/compose.yaml`을 `dc`로 줄여 쓴다.

```sh
alias dc='docker compose -f deploy/compose.yaml'
```

## 3. 첫 관리자와 사용자

스스로 가입하는 기능은 없다. 실행 중인 애플리케이션 컨테이너에서 첫 관리자를 만든다.

```sh
dc exec app python manage.py createsuperuser
```

`https://<WORKSHOP_SITE>/admin/`에 로그인해 사용자를 더 추가한다. 로그인한 사용자는 누구나 `/workspaces/`에서 워크스페이스를 만들 수 있고, 만든 사람이 첫 Owner가 된다. 그다음 Owner가 워크스페이스의 접근 페이지에서 역할을 부여한다. 관리자 계정이라고 워크스페이스 안에서 특별한 권한이 생기지는 않는다. 접근은 권한 부여로만 정해진다.

CI나 가져오기 자동화에는 사용자 대신 서비스 ID를 만든다. 서비스 ID는 Reader나 Author 역할 하나와 client-credentials OAuth 클라이언트를 받는다. 승인이나 게시는 절대 할 수 없다.

```sh
dc exec app python manage.py create_service_identity ci-import \
  --workspace <워크스페이스-slug> --granted-by <owner-사용자이름>
```

명령은 `client_id`와 `client_secret`을 한 번만 출력한다. 비밀값은 해시로 저장되어 다시 보여 줄 수 없다. `revoke_service_identity`로 서비스 ID를 폐기한다.

## 4. JWT 서명 키

`/api`와 `/mcp`용 액세스 토큰은 RSA 키로 서명한다. 기본값으로는 애플리케이션이 처음 쓸 때 키를 만들어 `keys` 볼륨(`/var/lib/workshop/keys/jwt-signing.pem`)에 저장한다. 이 볼륨은 지우지 말고 백업한다(§6). 키를 잃거나 바꾸면 이미 발급한 토큰이 모두 검증에 실패하고, 클라이언트는 다시 로그인해야 한다.

직접 준비한 키를 쓰려면 파일로 넘긴다. 아래 내용을 `deploy/compose.override.yaml`에 둔다. Compose는 `-f`를 주지 않을 때만 이 파일을 자동으로 읽으므로, `dc` 별칭에 `-f deploy/compose.override.yaml`을 더한다. 이 오버라이드는 토큰을 서명하거나 검증하는 서비스를 덮는다.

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

키를 만들고 컨테이너 사용자(uid·gid 10001)에게 넘긴다.

```sh
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out deploy/jwt-signing.pem
sudo chown 10001:10001 deploy/jwt-signing.pem
sudo chmod 400 deploy/jwt-signing.pem
```

Swarm 모드가 아니면 Compose는 파일을 그대로 바인드 마운트하고, 서비스 `secrets` 항목의 `uid`, `gid`, `mode`를 무시한다. 그래서 호스트의 파일 자체를 uid 10001이 읽을 수 있어야 한다. 그렇지 않으면 첫 토큰이나 JWKS 요청에서 애플리케이션이 `Permission denied`로 실패한다. 키는 암호화하지 않은 2048비트 이상의 RSA 키여야 한다. 아니면 `deploy/.env`의 `JWT_SIGNING_KEY`에 PEM 텍스트를 넣어도 된다. 이때 `\n` 문자열을 그대로 써도 된다. 어느 방식으로 넘긴 키든 생성 키보다 우선한다.

## 5. 선택 기능

Django + PostgreSQL 기본 구성에는 아래 기능이 하나도 필요 없다.

- **워커.** `deploy/.env`에서 `WORKER_ENABLED=true`로 두고 `worker` 프로필로 시작한다. 그러면 에디션 빌드 요청은 작업을 큐에 넣기만 하고, 워커가 그 작업을 실행한다.

  ```sh
  dc --profile worker up -d --wait
  ```

  워커가 없으면 에디션 빌드는 요청 안에서 실행된다. 실행 평가와 외부로 보내는 훅에는 워커가 필요하고, 워커 없이 켜면 `manage.py check`가 경고한다(`jobs.W001`). 이후의 `up`, `pull`, `down`에도 매번 `--profile worker`를 준다.
- **훅.** `HOOK_OUTBOUND_ENABLED`는 릴리스 웹훅을, `HOOK_INBOUND_ENABLED`는 `POST /api/events`의 에이전트 보고를 켠다. 외부 목적지는 `HOOK_ALLOWED_DESTINATIONS`에 오리진으로 적어야 한다. 호환표는 `/hooks/compatibility`에 있다.
- **실행 평가.** `EVALUATION_ENABLED`와 `EVALUATION_ALLOWED_IMAGES`로 워커 호스트의 일회용 Docker 컨테이너에서 후보를 실행한다. 이미지에는 Docker CLI가 없고, `deploy/compose.yaml`은 Docker 소켓을 마운트하지 않는다. 소켓을 마운트하면 워커가 호스트의 Docker 데몬을 제어하게 되므로, 그래도 되는 호스트에서만 평가를 돌린다.
- **HSTS.** Caddy는 이미 HTTP를 HTTPS로 넘긴다. `Strict-Transport-Security`를 더하려면 `deploy/Caddyfile`의 사이트 블록에 `header` 지시어를 넣는다. 브라우저가 이 설정을 기억하므로, 사이트를 HTTPS로만 제공하게 된 뒤에 켠다.

## 6. 백업과 복원

패키지 바이트, 리비전, 에디션, 사용자, 권한 부여는 모두 PostgreSQL에 있다. 그래서 백업은 데이터베이스 덤프와 JWT 서명 키 두 가지면 된다. 키는 `keys` 볼륨에서 백업하거나, 직접 준비한 키 파일(§4)을 안전하게 보관한다. Caddy 인증서(`caddy-data`)는 다시 발급받을 수 있으므로 선택이다.

**백업**은 스택이 도는 중에 한다.

```sh
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > workshop-db.dump
dc exec -T app tar -C /var/lib/workshop -cf - keys > workshop-keys.tar
```

두 파일 모두 비밀값을 담고 있으니 암호화하고 접근을 제한해서 보관한다.

**복원**은 빈 스택에 한다. 같은 호스트든 새 호스트든 같은 `deploy/.env`를 쓴다.

```sh
dc down -v                       # 이 호스트의 데이터를 바꿀 때만: 모든 볼륨을 지운다
dc up -d --wait db
dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error' < workshop-db.dump
dc run --rm --no-deps -T app tar -C /var/lib/workshop -xf - < workshop-keys.tar
dc up -d --wait
```

전체 `up`보다 먼저 덤프를 복원한다. 그러면 `migrate` 서비스는 스키마가 이미 있는 것을 보고 덤프보다 새로운 마이그레이션만 적용한다. 복원한 뒤 `/o/jwks.json`은 이전과 같은 키 ID(`kid`)를 내주므로, 백업 전에 발급한 토큰도 계속 검증된다.

## 7. 업그레이드와 되돌리기

1. 새 버전의 `CHANGELOG.md` 절을 읽는다.
2. 백업한다(§6).
3. 새 태그에서 배포 파일을 갱신하고, `deploy/.env`의 `WORKSHOP_IMAGE`를 새 태그로 바꾼다.
4. 이미지를 받고, 마이그레이션을 실행한 뒤 다시 시작한다.

   ```sh
   dc pull app migrate
   dc run --rm migrate
   dc up -d --wait
   dc ps
   ```

   애플리케이션이 시작할 때 마이그레이션이 자동으로 돌지는 않는다. `up`도 애플리케이션보다 먼저 `migrate` 서비스를 실행하므로, `run` 단계를 따로 두는 이유는 컨테이너를 바꾸기 전에 마이그레이션 오류를 보기 위해서다.

**되돌리기**는 `WORKSHOP_IMAGE`를 이전 태그로 돌려놓고 `dc up -d --wait`를 실행한다. 업그레이드에서 마이그레이션이 하나도 적용되지 않았을 때만 안전하다. 그런 경우 `dc run --rm migrate`가 `No migrations to apply.`를 출력한다. 여기서는 Django 마이그레이션을 거꾸로 돌리지 않는다. 업그레이드가 스키마를 바꿨다면 2단계에서 받은 백업을 이전 이미지와 함께 복원한다(§6).

## 8. 문제 해결

- **로그:** `dc logs --tail 100 app`(`migrate`, `caddy`, `worker`도 같다). 마이그레이션이 실패하면 `migrate`가 0이 아닌 코드로 끝나고 `app`은 시작하지 않는다.
- **`/healthz`가 `"scheme": "http"`로 나오거나, 로그인 후 `http://`로 넘어간다:** 애플리케이션이 전달된 헤더를 믿지 않은 것이다. 애플리케이션은 Caddy의 고정 주소 `172.30.80.2`(`deploy/compose.yaml`의 `TRUSTED_PROXIES`)만 믿는다. 둘을 함께 고치지 않는 한 `workshop` 네트워크의 서브넷을 바꾸지 않는다.
- **모든 페이지가 `400 Bad Request`:** 요청한 호스트 이름이 `WORKSHOP_SITE`와 다르다. `DJANGO_ALLOWED_HOSTS`가 이 값에서 나온다.
- **폼에서 CSRF 실패, 또는 OAuth `invalid issuer`·대상(audience) 오류:** 클라이언트가 쓰는 오리진이 `https://<WORKSHOP_SITE>`와 다르다. 둘 다 `WORKSHOP_SITE`에서 나온다.
- **`/o/jwks.json`이나 토큰 요청에서 `500`:** `dc logs app`에서 `SigningKeyError`를 찾는다(읽을 수 없거나 잘못된 키, §4).
- **인증서가 발급되지 않는다:** `dc logs caddy`를 확인한다. DNS가 이 호스트를 가리키고, 인터넷에서 80·443 포트에 닿을 수 있어야 한다.
- **배포 점검:** `dc exec app python manage.py check --deploy`. `SECURE_HSTS_SECONDS`(§5 참고)와 `SECURE_SSL_REDIRECT` 경고가 나온다. 두 번째 경고는 Caddy가 HTTPS로 넘기므로 예상된 것이다.
