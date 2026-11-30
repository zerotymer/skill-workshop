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
- 에디션 빌드처럼 오래 걸리는 작업은 SPEC §10 BL-02에서 워커를 도입하기 전까지 요청 안에서 동기로 처리한다.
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

**잠정:** Django를 ASGI로 실행하고 공식 MCP Python SDK 앱을 `/mcp`에 마운트하며, Django 서비스는 `sync_to_async`로 호출한다. SDK 인증 연동이 위 JWT 검증과 맞는지 확인한 뒤 최종 확정한다. 대안은 Django 뷰에서 JSON-RPC를 직접 구현하는 것이다.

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
| MCP 구현 | 공식 MCP Python SDK를 ASGI로 마운트 | 잠정, M6에서 재검토 |
| 서명 키 | `.env` 우선, 없으면 한 번 생성해 `.keys/`에 보관 | 확정 |
| 스킬 이름 | ASCII `[a-z0-9-]`, 1~64자, `skills-ref` 규칙도 함께 적용 | 확정(M3) |
| 소유권 | Owner는 접근 관리만 한다. 콘텐츠 작업에는 콘텐츠 역할이 필요하다. Owner는 팀이 아니라 사용자다 | 확정(M3) |
| 번역 검토 | 두 단계: 요약 내용 승인, 에디션 다이제스트 승인 | 확정(M4) |
| 토큰 폐기 | 리소스 서버는 토큰이 저장되어 있는지도 확인해 폐기를 즉시 반영한다 | 확정(M5) |
| 서비스 아이덴티티 | 승인·게시·관리를 못 하는 표시된 사용자. 그 클라이언트에는 게시 scope가 없다 | 확정(M5) |
| 리디렉트 URI 스킴 | `http`와 `https` 모두 허용. HTTPS 강제는 애플리케이션이 아니라 리버스 프록시 계층(BL-01)의 책임이다. 루프백 포트는 RFC 8252를 따른다 | 확정(M5) |
