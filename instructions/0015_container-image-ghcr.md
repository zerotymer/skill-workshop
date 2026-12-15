# 0015 — 컨테이너 이미지와 GHCR 배포

> UUID: ba0f245a-3629-4504-8aea-8d52f2a933dc
> Status: IN_PROGRESS

## 목표

SPEC의 기본 배포 단위(Django 애플리케이션 하나 + PostgreSQL)를 컨테이너 이미지 하나로 포장하고, CI가 통과한 커밋만 GHCR(`ghcr.io/zerotymer/skill-workshop`)에 올린다. 워커와 Caddy는 같은 이미지·공식 이미지로 선택해서 붙인다.

## 결정

- 정적 파일은 WhiteNoise로 앱이 직접 내려준다. 별도 웹 서버나 볼륨이 필요 없다.
- 이미지는 linux/amd64 하나만 만든다.
- 이미지에는 비밀값(JWT 키, `.env`, `.keys/`)을 넣지 않는다. 마이그레이션은 시작 시 자동 실행하지 않고 별도 일회성 명령으로 돌린다.
- 실행 평가(BL-02)는 Docker 데몬이 필요하므로 이미지에 Docker CLI를 넣지 않고, 소켓 마운트도 예시에 넣지 않는다. 문서로만 안내한다.

## 작업

1. **정적 파일**
   - `whitenoise`를 의존성에 추가하고 미들웨어를 `SecurityMiddleware` 바로 뒤에 둔다.
   - `STATIC_ROOT`를 설정한다(환경 변수로 바꿀 수 있음).
   - 해시 이름과 압축을 쓰는 매니페스트 저장소는 `STATIC_MANIFEST`로 켠다. 이미지에서는 켜고, 개발·테스트에서는 꺼서 `collectstatic` 없이도 동작하게 한다.
   - `DEBUG`에서는 finder로 바로 내려줘서 uvicorn 개발 서버에서도 관리 화면 CSS가 보이게 한다.
2. **이미지**
   - `Dockerfile`(멀티스테이지, uv 고정 버전, `uv sync --locked --no-dev`, 빌드 단계에서 `collectstatic`)과 `.dockerignore`.
   - root가 아닌 사용자로 실행한다. 기본 명령은 `uvicorn --no-proxy-headers`이다.
   - 실행에 필요한 파일만 복사한다(테스트·지시서·참조문서 제외).
3. **배포 예시**
   - `deploy/compose.yaml`: PostgreSQL, 일회성 `migrate`, 앱, Caddy, 선택 워커(profile).
   - Caddy 신뢰를 위해 고정 서브넷을 쓰고 `TRUSTED_PROXIES`에 넣는다.
   - 필수 비밀값은 비어 있으면 compose가 실패하게 한다. JWT 키는 파일 시크릿으로 넘긴다.
4. **스모크 테스트**
   - `deploy/smoke-test.sh`: 이미지를 PostgreSQL과 함께 띄워 `migrate`, `/healthz`, 정적 파일(해시 이름, 장기 캐시 헤더), 비 root 실행, 이미지에 비밀·테스트 파일이 없는지를 확인한다. 로컬과 CI에서 같은 스크립트를 쓴다.
5. **CI**
   - `ci.yml`에 `image` 작업을 추가한다. PR에서는 빌드와 스모크 테스트만 한다.
   - `main` 푸시와 `v*` 태그에서는 lint·test·e2e가 모두 통과한 뒤에만 GHCR에 푸시한다. 인증은 `GITHUB_TOKEN`(`packages: write`는 이 작업에만)으로 한다.
   - 태그: `main`, `sha-<short>`, 버전 태그에서는 `X.Y.Z`, `X.Y`, `latest`. 액션은 커밋 SHA로 고정한다.
6. **문서**
   - CLAUDE(`_ko`), ARCHITECTURE(`_ko`)에 이미지·배포 방법과 결정을 적는다. `.env.example`에 새 변수를 적는다.

## 완료 기준

- `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`가 통과한다.
- 정적 파일 테스트: 매니페스트 저장소에서 해시 이름 파일이 장기 캐시 헤더와 함께 내려온다.
- 로컬에서 `bash deploy/smoke-test.sh`가 통과한다.
- CI의 `image` 작업이 PR에서 통과한다(푸시는 머지 후 `main`에서 일어난다).
