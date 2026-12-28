# Skill Workshop 최소 아키텍처

**초안 0.1 · 2026-11-30** · [`SPEC_ko.md`](SPEC_ko.md)를 구현한다. 영어판: [`ARCHITECTURE.md`](ARCHITECTURE.md).

범위: SPEC §9 인수 기준 1~14를 충족하는 가장 작은 배포. SPEC §10의 선택 통합(Gitea, 기계 번역, 워커, Caddy, Hook)은 제외한다.

## 1. 전체 구성

```
 브라우저(세션)          REST 클라이언트/CI(JWT)        MCP 클라이언트(JWT)
      │                         │                           │
      ▼                         ▼                           ▼
┌──────────────────── Django 프로젝트 1개 (ASGI) ─────────────────────┐
│ 어댑터       web/      api/ (/api, DRF)   mcp/ (/mcp)   oauth/ (/o, /.well-known) │
│                 └──────────────┬───────────────┘                     │
│ 애플리케이션  services: import · freeze · review · publish/rollback   │
│                         · edition build · visibility · grants         │
│ 권한         access: visible_*() 쿼리셋 + can(actor, action, obj)     │
│ 도메인       domain/: manifest 다이제스트 · 경로 규칙 · 링크 해석       │
└──────────────────────────────┬────────────────────────────────────────┘
                               ▼
              PostgreSQL (메타데이터, 원본 바이트, 감사 기록)
```

- 프로세스는 Django와 PostgreSQL 두 개뿐이다. Redis, Celery, 객체 저장소는 쓰지 않는다.
- 오래 걸리는 작업은 백그라운드 워커(SPEC §10 BL-02, `workshop/jobs`)에서 처리한다. PostgreSQL 작업 테이블, `manage.py run_worker`, 갱신 가능한 임대를 쓴다. 첫 작업 종류는 에디션 빌드다. 별도 워커가 있으면(`WORKER_ENABLED`) 요청은 등록만 한다. 없으면(Django + PostgreSQL 기본 배포) 요청이 같은 선점·핸들러로 그 작업 하나만 바로 실행하므로, 워커는 계속 선택 사항이다(SPEC §9 기준 1). 실행 평가와 외부 훅 전송은 워커가 필요하며, `manage.py check`가 경고한다(`jobs.W001`). 실행 평가(`workshop/evaluations`)는 후보를 일회용 Docker 컨테이너에서 실행한다.
- 어댑터는 얇게 유지한다. web, REST, MCP가 같은 서비스 함수를 호출해야 권한과 결과가 어긋나지 않는다.

## 2. 모듈

| 모듈 | 내용 | SPEC |
|---|---|---|
| `domain/` | Django를 import하지 않는 순수 Python. manifest v1·edition v1 다이제스트, 경로 규칙(NFC, `..`, 대소문자 충돌), ZIP 해제 한도, Markdown 상대 링크 해석 | §2, §3 |
| `accounts` | User, Workspace, Team, Membership, RoleGrant, GrantEvent. 마지막 Owner 제거 방지 | §6 |
| `skills` | Skill, Draft, Blob, PackageRevision, RevisionFile, Approval, ReleaseEvent, VisibilityEvent | §3, §5 |
| `editions` | Summary(경로·로케일·리뷰 상태), ReaderEdition, 렌더러, 정적 ZIP 내보내기 | §4 |
| `access` | 모든 조회의 출발점인 `visible_skills(actor)`와 `can()`. 404와 403 판정을 이곳에서만 한다 | §6, §7 |
| `web`, `api`, `mcp`, `oauth` | 인증 방식만 다르고 같은 서비스를 호출하는 어댑터 | §7, §8 |

## 3. 데이터 모델 핵심

- **Blob:** 기본키는 `sha256`, 내용은 `bytea`. 업로드 크기 한도로 크기를 제한한다.
- **스킬 이름:** SPEC §5가 스킬을 `/skills/{name}`으로 가리키므로 전역에서 유일하다.
- **PackageRevision:** `(skill, digest)`가 유일하므로 리비전은 항상 소유 스킬을 거쳐 찾는다. 같은 트리는 기존 행을 재사용한다. RevisionFile에는 `(revision, path)` 유니크 제약을 둔다.
- **Skill:** `published_revision` 포인터를 가진다. 게시와 롤백은 한 서비스가 한 트랜잭션으로 처리한다. `select_for_update`로 잠그고, 기대하는 현재 다이제스트와 비교하고(불일치 시 409), 승인과 권한을 다시 확인하고, 포인터를 옮기고, ReleaseEvent를 추가한다.
- **Review:** 추가만 가능하며, 리비전 하나(곧 그 다이제스트)에 묶인다. 가장 최근 리뷰가 승인이고 그 리뷰어가 리비전 기여자가 아닐 때 승인된 것으로 본다.
- **기여자:** 초안의 경로마다 그 경로를 추가하거나 바꾼 사람을 모두 기록하고, 초안은 경로를 삭제한 사람을 기록한다. 고정할 때 이들을 리비전에 더하며, 같은 트리가 기존 리비전을 재사용할 때도 더한다. 그래서 고쳤다가 되돌려도 승인이 무효가 된다. 같은 바이트를 다시 가져오는 것은 편집이 아니다.
- **RoleGrant:** 사용자 또는 팀 하나에 역할 하나를 워크스페이스나 스킬 범위로 부여한다. Owner는 사용자에게만 워크스페이스 범위로 부여해 마지막 Owner 확인을 단순하게 유지한다. GrantEvent는 부여, 회수, 팀 구성원 변경을 기록한다.
- **ReaderEdition:** `(revision, locale)`마다 현재 포인터가 하나 있으며, 전체 내보내기를 빌드·검증한 뒤에만 바꾼다. 과거 에디션은 보존한다.
- **공개 여부:** 게시와 별개인 필드이며, 바꿀 때마다 감사 이벤트를 남긴다.

## 4. 인증과 인가

- 웹: Django 세션과 CSRF. 비공개 응답에는 `Cache-Control: private, no-store`를 붙인다.
- REST와 MCP: Bearer JWT. JWT는 신원만 증명하고, `access`가 요청마다 DB 권한을 다시 확인한다.
- Django OAuth Toolkit(DOT)은 기본값에서 다음을 바꿔야 한다.
  - **JWT 발급.** DOT는 기본으로 불투명 토큰을 발급한다. `ACCESS_TOKEN_GENERATOR`를 RS256 JWT 생성기로 바꾸고 JWKS 엔드포인트를 제공한다. `kid`는 RFC 7638 지문이다.
  - **audience.** 기본 `RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR`는 접두사 일치이며 audience가 없는 토큰을 허용한다. 정확히 일치하고 audience가 없으면 거부하는 검증기로 바꿔 `/api`와 `/mcp` 토큰을 분리한다.
  - **refresh 토큰.** `ROTATE_REFRESH_TOKEN`과 `REFRESH_TOKEN_REUSE_PROTECTION = True`, 그리고 RFC 9700 `COMPLIANT_*` 설정 묶음.
  - **탐색.** RFC 9728 메타데이터 뷰와 401 응답의 `WWW-Authenticate` 헤더는 직접 구현한다.

### 서명 키

1. RS256 개인 키(PEM)를 `.env`에서 읽는다. `JWT_SIGNING_KEY` 또는 PEM 파일 경로인 `JWT_SIGNING_KEY_FILE`.
2. 둘 다 없으면 처음 시작할 때 키를 생성해 `.keys/jwt-signing.pem`(권한 0600)에 저장한다. 배타적 생성으로 원자적으로 만들어 동시에 뜬 워커들도 같은 키를 쓰게 한다. 이후에는 그 파일을 재사용하고, 자동 생성 키라는 경고를 로그에 남긴다.
3. `.env`와 `.keys/`는 Git으로 추적하지 않는다. 키 교체는 수동 절차로 문서화한다. 기존 토큰이 만료될 때까지 JWKS에 이전 키와 새 키를 함께 게시한다.

## 5. REST API

`/api` 아래 Django REST Framework. Bearer JWT로만 인증한다(`workshop/api/auth.py`. 세션이나 쿼리 문자열 토큰은 받지 않는다). 뷰는 `services`와 `access`를 호출하며, 시리얼라이저에 업무 규칙을 두지 않는다.

M5에서 구현한 내용:
- **토큰 발급.** `workshop/oauth/tokens.py`가 DOT의 `ACCESS_TOKEN_GENERATOR`이다. DOT는 RFC 8707 resource를 토큰 생성 뒤 저장할 때에야 확정하므로, 생성기가 직접 확정하고 `{origin}/api`나 `{origin}/mcp` 중 정확히 하나를 요구한다(아니면 `invalid_target`). oauthlib가 refresh 토큰에도 JWT 생성기를 쓰지 않도록 `REFRESH_TOKEN_GENERATOR`를 명시한다. `OIDC_ISS_ENDPOINT`로 인가 응답의 RFC 9207 `iss`를 메타데이터 발급자와 맞춘다. 토큰 엔드포인트는 JSON 오류에 `application/json`이 붙도록 감싼다.
- **검증.** `workshop/oauth/resource.py`(MCP와 공유)가 RS256 서명, 발급자, 정확한 audience, 만료를 확인한 뒤, 토큰이 아직 저장되어 있는지(그래서 폐기와 refresh 묶음 폐기가 즉시 적용된다), 주체가 활성 사용자인지 확인한다. 토큰은 해시로 저장한다(RFC 9700 토큰 저장).
- **확인 순서.** 토큰이 없거나 잘못되면 401과 `WWW-Authenticate: Bearer resource_metadata=...`, scope가 없으면 403 `insufficient_scope`, 그다음 정책에서 안 보이면 404, 금지면 403. 익명은 공개 콘텐츠만 읽을 수 있고, 그 밖에는 존재 여부와 관계없이 401이다.
- **scope.** `skills:read`(읽기), `drafts:write`(가져오기·고정), `reviews:approve`, `releases:publish`(게시·롤백·공개 전환).
- **서비스 아이덴티티.** `ServiceIdentity` 사용자는 Owner·Reviewer·Maintainer 권한을 갖지 못하고, 그 client credentials 클라이언트는 `reviews:approve`, `releases:publish`를 요청할 수 없다. client credentials 토큰의 `sub`는 클라이언트에 등록된 사용자다. `manage.py create_service_identity`가 사용자, 권한, 클라이언트를 함께 만든다.
- **공개 전환.** `PackageRevision.is_public`과 추가만 가능한 `VisibilityEvent`. 게시된 적 있는 리비전만 공개할 수 있다. 공개 리비전, 그 파일, 게시된 에디션은 웹과 REST에서 누구에게나 보인다. 릴리스 이력은 호출자가 볼 수 없는 리비전을 빼고, 보이지 않는 이전 다이제스트는 가린다.

## 6. MCP

`/mcp`에서 Streamable HTTP로 도구 세 개를 제공한다. `search_skills`(페이지 나누기 전에 권한 필터 적용), `get_skill`(다이제스트 선택과 `SKILL.md`), `read_reference`.

**확정(M6):** 공식 MCP Python SDK(`mcp` 2.3.0, `MCPServer`)가 `/mcp`를 제공한다. `workshop/config/asgi.py`는 `/mcp`를 SDK의 Starlette 앱으로, lifespan도 그 앱으로 보내고(세션 관리자를 실행한다. Django에는 lifespan이 없다), 나머지는 Django로 보낸다. `uvicorn workshop.config.asgi:application`으로 실행한다.
- **인증.** SDK의 bearer 미들웨어가 `WorkshopTokenVerifier`를 호출하고, 이 검증기는 REST와 같은 `workshop/oauth/resource.py`를 MCP audience로 감싼다. `AuthSettings`는 `skills:read`를 요구하고 토큰 resource를 확인한다. SDK가 401(`invalid_token`, `resource_metadata`)과 403(`insufficient_scope`)을 보내며, ASGI 래퍼가 SPEC §8 1단계처럼 401 헤더에 `scope="skills:read"`를 더한다.
- **MCP 요청에는 항상 토큰이 필요하다.** MCP에는 익명 모드가 없다. 클라이언트는 401을 받아야 인가 절차를 찾는다. 공개 리비전은 권한이 없는 로그인 사용자도 MCP로 읽을 수 있지만, 익명 공개 읽기는 웹과 REST에서만 된다.
- **계정이 있으면 누구나 토큰을 받는다.** 기본 공개 OAuth 클라이언트(`settings.PUBLIC_CLIENT_ID`, 기본값 `skill-workshop`)가 항상 있다. `workshop/oauth/clients.py`가 `migrate`할 때마다 만들거나 갱신한다. PKCE, 임의 포트의 루프백 리디렉트(`127.0.0.1`과 `localhost`, RFC 8252), 동의 화면을 쓰며, `PUBLIC_CLIENT_SCOPES`(기본값 `skills:read`)만 요청할 수 있다. 토큰에는 로그인한 사용자 본인의 권한만 담긴다. `/connect` 화면이 MCP URL과 client ID를 안내한다.
- **도구**는 호출마다 토큰 주체를 사용자로 바꾸고 `workshop/mcp/queries.py`(동기, `sync_to_async`)로 읽으므로 권한을 호출마다 다시 확인한다. MCP는 보이면서 한 번이라도 게시된 리비전만 제공하고, 없는 것과 안 보이는 것은 같은 도구 오류를 낸다. 결과는 Pydantic 모델이라 클라이언트가 출력 스키마와 구조화된 내용을 받는다. 바이너리나 1 MiB를 넘는 파일은 REST를 안내하며 거절한다.
- **전송.** 상태 없는 Streamable HTTP(서버에 세션 상태가 없어 워커를 여러 개 띄울 수 있다). DNS 리바인딩 방어는 `ALLOWED_HOSTS`와 `WORKSHOP_ORIGIN`의 호스트를 허용한다.

## 7. 리더 에디션과 내보내기

- Markdown은 원시 HTML을 끈 `markdown-it-py`로 렌더링하고, 링크 스킴은 허용 목록으로 제한한다. 내부 링크는 내보내기 기준 상대 경로로 바꾼다.
- 결정적 출력: ZIP 항목 정렬, 타임스탬프와 권한 고정, 정렬된 JSON 메타데이터. 같은 입력은 항상 같은 `edition_digest`를 낸다.
- 로컬 CSS 파일 하나만 쓴다. JavaScript와 CDN은 쓰지 않는다.
- 트리 구성: `index.html`, Markdown·텍스트 파일마다 `pages/<path>.html`, 원본 바이트를 담은 `files/<path>`(HTML·SVG·JavaScript 같은 실행 가능한 형식은 `.download`를 붙이고 `download` 링크로만 연결), `style.css`, `edition.json`(패키지 다이제스트, 로케일, 작성자·검토자를 포함한 승인된 요약, 렌더러 버전. 에디션 다이제스트는 넣지 않는다). 렌더러는 `workshop/editions/render.py`이며 Django를 import하지 않는다.
- 빌드할 때마다 `validate_export()`를 실행한다. 모든 상대 `href`·`src`는 트리 안을 가리켜야 하고, 밖을 가리킬 수 있는 것은 `<a>`(http, https, mailto)뿐이며, 스크립트·프레임·이벤트 핸들러는 거부한다. 빌드가 실패하면 에디션이 생기지 않으므로 현재 포인터는 이전 에디션을 유지한다.
- 검토는 두 단계다. Reviewer가 요약마다 정확한 내용(섹션과 원본 파일의 해시)을 승인하고, 승인된 요약만 렌더링한다. 나머지는 언어 표시와 함께 원문을 보여 준다. 그다음 Reviewer가 에디션 다이제스트를 승인하고 Maintainer가 `(revision, locale)` 포인터로 게시한다. 요약 작성자는 어느 쪽도 승인할 수 없다. 요약을 새 리비전으로 가져오면 승인되지 않은 초안이 된다.
- 온라인에서는 `/editions/{digest}/...`로 제공하며, CSP는 에디션 자체의 스타일과 이미지만 허용한다. `files/` 아래 파일은 첨부 파일로 내려준다. Reader는 자기가 읽을 수 있는 리비전에 게시된 에디션만 볼 수 있다.

## 8. 개발 환경

- `uv`, `pytest`와 `pytest-django`, `ruff`, PostgreSQL만 띄우는 `docker compose`.
- `skills-ref`는 버전을 고정한다(SPEC §2). Python과 Django·DOT 버전 지원은 착수할 때 확인한다.
- 테스트: SPEC §9 인수 기준 하나마다 통합 테스트 하나를 대응시킨다. 다이제스트처럼 바이트가 정확해야 하는 규칙은 고정 테스트 벡터로 단위 테스트한다.

## 9. 마일스톤 (마일스톤마다 지시서 하나)

| 순서 | 범위 | 인수 기준 |
|---|---|---|
| M1 | 프로젝트 골격, 개발 환경, `domain` 다이제스트와 경로 규칙, 서명 키 로딩 | 2, 3(도메인 단위) |
| M2 | 가져오기, 초안, 고정, 게시, 롤백, 원본·ZIP 다운로드(세션) | 2, 3, 6, 7 |
| M3 | 워크스페이스, 역할, 권한 부여, `access`, 리뷰·승인 | 8, 9, 10 |
| M4 | 번역 요약, 리더 에디션, 정적 내보내기 | 1, 4, 5 |
| M5 | OAuth와 JWT, REST `/api`, 공개 전환 | 11, 13, 14 |
| M6 | MCP `/mcp`, 탐색부터 PKCE까지 전체 흐름 | 12 |

## 10. 결정 사항

| 주제 | 결정 | 상태 |
|---|---|---|
| REST 프레임워크 | Django REST Framework | 확정 |
| MCP 구현 | 공식 MCP Python SDK를 ASGI로 마운트 | 확정(M6) |
| MCP 접근 | 토큰 보유자만. 계정이 있으면 누구나 기본 공개 클라이언트로 읽기 토큰을 받는다 | 확정(M6) |
| 서명 키 | `.env` 우선, 없으면 한 번 생성해 `.keys/`에 보관 | 확정 |
| 스킬 이름 | ASCII `[a-z0-9-]`, 1~64자, `skills-ref` 규칙도 함께 적용 | 확정(M3) |
| 소유권 | Owner는 접근 관리만 한다. 콘텐츠 작업에는 콘텐츠 역할이 필요하다. Owner는 팀이 아니라 사용자다 | 확정(M3) |
| 번역 검토 | 두 단계: 요약 내용 승인, 에디션 다이제스트 승인 | 확정(M4) |
| 토큰 폐기 | 리소스 서버는 토큰이 저장되어 있는지도 확인해 폐기를 즉시 반영한다 | 확정(M5) |
| 서비스 아이덴티티 | 승인·게시·관리를 못 하는 표시된 사용자. 그 클라이언트에는 게시 scope가 없다 | 확정(M5) |
| 훅 작성(BL-03) | `workshop/hooks`: 워크스페이스·스킬 범위 구독, 변경할 수 없는 버전(이벤트와 핸들러 설정), 추가만 가능한 검토·감사 기록, 서버에만 두고 한 번만 보여 주는 서명 비밀. 권한은 훅의 범위를 따른다(`policy.can_in_scope`). Author가 편집하고, 그 버전을 쓰지 않은 Reviewer가 승인하며, Maintainer가 활성화·해제한다. 대상은 관리자가 정한 `HOOK_ALLOWED_DESTINATIONS` origin과 맞아야 한다(활성화 때 다시 확인). 시험 실행은 예시 봉투, 서명 미리보기, 오류를 돌려주며 연결을 열지 않는다. 이벤트는 `release.published`, `release.rolled_back`, 스키마 버전 1. 전송은 BL-04 | 확정(BL-03) |
| 훅 전송과 에이전트 이벤트(BL-04) | 방향마다 따로 켠다(`HOOK_OUTBOUND_ENABLED`, `HOOK_INBOUND_ENABLED`). 기본값은 둘 다 꺼짐. **외부 전송:** publish·rollback 트랜잭션 안에서 `HookDelivery`(outbox)와 `hook.deliver` 작업을 함께 기록하고, 릴리스 하나의 이벤트 ID를 모든 구독이 공유한다. 워커가 저장된 본문을 `Workshop-Signature`(`t=…,v1=…`, 유효한 비밀마다 `v1` 하나)와 함께 POST한다. 보낼 때 허용 목록을 다시 확인하고, 리다이렉트를 따라가지 않으며, 프록시 환경 변수를 쓰지 않는다. 2xx만 성공이다. 재시도에는 상한이 있고(`HOOK_DELIVERY_MAX_ATTEMPTS`), 마지막 오류를 기록하며, 실패해도 릴리스는 그대로다. Maintainer는 같은 이벤트 ID와 바이트로 재전송하거나 비밀을 교체한다(이전 비밀은 `HOOK_SECRET_ROTATION_GRACE_SECONDS` 동안 함께 서명). **수신:** `POST /api/events`는 스킬에 역할이 있고 `events:write` 범위를 가진 서비스 아이덴티티의 `skill.invoked`만 받는다. 워크스페이스·스킬·리비전이 서로 맞고 그 아이덴티티가 볼 수 있어야 한다. `data`에는 클라이언트와 그 어댑터가 지원하는 관측 항목만 허용한다. (보낸 쪽, 이벤트 ID)로 중복을 제거하고, `revoke_service_identity`로 폐기한다. 호환표는 `workshop/hooks/adapters.py`(`/hooks/compatibility`)이고, 지원하지 않는 관측 항목은 unavailable로 표시한다. 어댑터 템플릿은 `adapters/`에 있다(Claude Code의 `Skill` 도구 PostToolUse·PostToolUseFailure, 범용 curl) | 확정(BL-04) |
| 백그라운드 워커(BL-02) | 고정된 `input_digest`, 시도 횟수, 상태, 결과를 기록하는 PostgreSQL `Job` 테이블. `FOR UPDATE SKIP LOCKED`로 선점하고, heartbeat 스레드가 임대를 갱신하며, 현재 임대 소유자만 결과를 기록한다. 만료된 임대는 다른 워커가 인수하고, 실패는 `max_attempts`까지 지연 후 재시도한다. 종류·입력마다 활성 작업은 하나뿐이다. 에디션 빌드는 실행할 때 고정된 입력과 요청자 권한을 다시 확인한다. 실행 평가는 두 번째 작업 종류다(아래 행) | 확정(BL-02 워커 부분) |
| 실행 평가(BL-02) | `workshop/evaluations`. `EVALUATION_ENABLED`를 켜야 동작한다. 범위의 Maintainer가 프로필을 정한다: 운영자의 `EVALUATION_ALLOWED_IMAGES`에 있는 이미지, 명령, 시간 제한, 메모리 제한. 프로필은 고치지 않고 끈 뒤 새로 만든다. Author·Reviewer·Maintainer가 리비전 다이제스트와 프로필 내용에 고정된 `evaluation.run` 작업을 요청한다. 워커는 기능, 권한, 프로필, 이미지, 고정 입력을 다시 확인한 뒤 패키지를 일회용 Docker 컨테이너(`DockerRunner`)에서 실행한다: 네트워크 없음, 루트와 `/skill` 읽기 전용, capability 전부 제거, no-new-privileges, uid 65534, 메모리·PID·CPU 제한, tmpfs `/tmp`, `--pull never`, 환경에 Workshop 자격 증명 없음. 컨테이너에는 작업 라벨을 붙이고, 작업을 인수한 워커는 이전 컨테이너를 먼저 지운다. 출력은 상한까지만 저장하고, 마지막 줄 `WORKSHOP_RESULT {json}`을 결과로 기록한다. 결과는 작업 결과이므로 종료 결과는 하나다. 평가는 릴리스 포인터를 바꾸지 않고 게시를 막지도 않는다 | 확정(BL-02) |
| `npx skills`(BL-05) | `/.well-known/agent-skills/index.json`과 `/skills/{name}/...`에 well-known 탐색 목록 v0.2.0을 제공하며, 익명으로 읽을 수 있는 공개 릴리스만 싣는다. 항목은 평평한 `skill.zip`(CLI 요구대로 `SKILL.md`가 루트)을 가리키고, `package.zip`은 루트 디렉터리를 유지한다. 두 ZIP 모두 리비전마다 한 번 저장해(`PackageArchive`) 목록 digest가 항상 내려주는 바이트와 일치한다. `skills@1.9.1`로 종단 간 테스트 | 확정(BL-05) |
| 리버스 프록시(BL-01) | Caddy가 HTTPS를 종료한다. 앱은 `X-Forwarded-Proto/For`를 `TRUSTED_PROXIES`에서 온 것만 신뢰하고(ASGI 최상위에서 한 번 적용), `X-Forwarded-Host`는 쓰지 않으며, 외부 URL은 `WORKSHOP_ORIGIN`에서만 만든다. MCP 스트림을 위해 `flush_interval -1`, 압축 없음 | 확정(BL-01) |
| 컨테이너 이미지(0015) | `Dockerfile` 이미지 하나(linux/amd64, root가 아닌 uid 10001)가 앱을 실행한다(`uvicorn --no-proxy-headers`). 워커는 같은 이미지에 `python manage.py run_worker`를 쓴다. 정적 파일은 앱이 WhiteNoise로 내려준다. `collectstatic`은 빌드 때 돌고, `STATIC_MANIFEST`가 해시·압축·장기 캐시 이름을 켠다. 이미지에 비밀값은 없고, 마이그레이션은 시작 시 자동이 아니라 일회성 `migrate` 명령이다. `deploy/compose.yaml`은 PostgreSQL, 마이그레이션, Caddy(고정 주소의 유일한 신뢰 프록시), 선택 워커 profile을 붙인다. 이미지에 Docker CLI가 없고 예시는 Docker 소켓을 마운트하지 않으므로, 실행 평가는 Docker 호스트의 워커가 필요하다. CI는 매번 이미지를 빌드하고 스모크 테스트(`deploy/smoke-test.sh`)를 돌리며, lint·test·e2e가 통과하면 `main`(`main`, `sha-…`)과 `v*` 태그(`X.Y.Z`, `X.Y`, `latest`)에서 `ghcr.io/zerotymer/skill-workshop`에 푸시한다 | 확정(0015) |
| 운영(0017) | `references/DEPLOYMENT_ko.md`(쌍 `DEPLOYMENT.md`)가 `deploy/compose.yaml`의 운영자 가이드다. 운영 환경은 `:main`이 아닌 릴리스 태그를 고정한다. 패키지 바이트가 데이터베이스에 있으므로 백업은 PostgreSQL 덤프와 JWT 서명 키 두 가지로 충분하고, Caddy 인증서는 다시 발급받을 수 있다. 업그레이드는 컨테이너를 바꾸기 전에 일회성 `migrate`를 돌린다. 마이그레이션을 넘어 되돌릴 때는 마이그레이션을 거꾸로 돌리지 않고 백업을 복원한다. Compose는 Swarm이 아니면 secret의 `uid`·`gid`·`mode`를 무시하므로, 직접 준비한 키 파일은 uid 10001이 소유해야 한다 | 확정(0017) |
| 리디렉트 URI 스킴 | `http`와 `https` 모두 허용. HTTPS 강제는 애플리케이션이 아니라 리버스 프록시 계층(BL-01)의 책임이다. 루프백 포트는 RFC 8252를 따른다 | 확정(M5) |
