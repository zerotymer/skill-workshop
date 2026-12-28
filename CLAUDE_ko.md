# CLAUDE.md

이 파일은 이 저장소에서 작업하는 Claude Code(claude.ai/code)를 위한 지침이다.

## 프로젝트 상태

Skill Workshop은 Agent Skills 패키지를 게시·버전 관리·번역·배포하는 서비스다. 구현은 아키텍처 문서의 마일스톤을 따르며, M1(프로젝트 골격과 `workshop/domain/`)이 출발점이다. 설계는 `references/SPEC.md`(영어)와 `references/SPEC_ko.md`(한국어)에 있다. 두 파일은 번역 쌍이므로 함께 수정한다. 무엇이든 설계하거나 구현하기 전에 관련 SPEC 절을 읽는다. `references/ARCHITECTURE_ko.md`(영어판 `ARCHITECTURE.md`)에 선택한 최소 아키텍처, 모듈 경계, 마일스톤, 결정 사항이 있다. 이를 따르고, 결정이 바뀌면 두 파일을 함께 고친다.

스택(SPEC §1, §8): 최소 배포는 Django 애플리케이션 하나(`workshop/`, ASGI로 실행)와 PostgreSQL이며, 인가 서버는 Django OAuth Toolkit을 쓴다. Gitea, 기계 번역, 백그라운드 워커, Caddy 리버스 프록시는 선택 통합(SPEC §10 백로그)이며 기본 요구 사항으로 만들지 않는다.

## 아키텍처 불변 조건

아래 규칙은 SPEC의 여러 절에 걸쳐 있어 따로 보면 깨뜨리기 쉽다.

- **계층.** 웹 화면, REST API(`/api`), 원격 MCP(`/mcp`)는 같은 Django 애플리케이션 서비스 위의 얇은 어댑터다. 도메인 규칙(식별, 불변 리비전, 게시 포인터, 에디션)은 HTTP, Git, 모델 제공자와 독립적으로 유지한다.
- **서로 독립된 두 다이제스트.** 패키지 리비전 ID(`sha256:…`, 접두어 `skill-package-v1`)는 설치 가능한 패키지만 다룬다. 리더 에디션 다이제스트(접두어 `skill-edition-v1`)는 정적 HTML 내보내기를 다룬다. 번역이나 렌더러를 바꾸면 에디션 다이제스트만 바뀌고 패키지 다이제스트는 바뀌지 않는다. 둘 다 SPEC §3의 바이트 단위 매니페스트 알고리즘을 쓴다.
- **불변성과 게시.** 초안은 바꿀 수 있다. 리뷰·승인·게시는 고정된 다이제스트에 묶인다. 게시와 롤백은 같은 트랜잭션 포인터 이동이며, 기대하는 현재 리비전을 확인하고(충돌 시 409) 감사 이벤트를 추가한다.
- **원본 바이트 보존.** 가져오기·내보내기는 파일 내용과 줄 끝을 바이트 단위로 그대로 유지한다. 가져오기나 렌더링 중에 번들 스크립트를 실행하지 않는다.
- **접근 제어.** 다이제스트 URL, 에디션 자산, 매니페스트를 포함해 모든 목록·상세·다운로드 요청에서 접근을 확인한다. 호출자가 볼 수 없는 리소스는 404, 보이는 리소스에 대한 금지된 작업은 403을 반환한다. 블롭 중복 제거가 다른 스킬에 대한 접근 권한을 주지 않는다. 만료되지 않은 JWT가 있어도 요청마다 데이터베이스 권한을 다시 확인한다. 새 리비전은 비공개로 시작하며, 공개 전환은 별도로 감사되는 작업이다.
- **직무 분리.** 후보를 편집한 사람은 그 후보를 승인할 수 없다. 서비스 아이덴티티(Gitea 가져오기, 평가 워커)는 승인하거나 게시할 수 없다.

SPEC §9에 구현이 충족해야 할 인수 기준이 있다. `references/ACCEPTANCE.md`(한국어 쌍 `ACCEPTANCE_ko.md`)는 기준의 각 항목을 증명하는 테스트와 연결한다. 그런 테스트를 바꾸거나 옮기면 두 표를 함께 고친다(인용한 테스트가 없으면 `tests/acceptance/test_traceability.py`가 실패한다).

## 개발 명령

Python 3.14를 `uv`로 관리한다. 먼저 `.env.example`을 `.env`로 복사한다. 설정은 모두 환경 변수나 `.env`에서 읽는다.

- `docker compose up -d --wait`: 개발용 PostgreSQL을 띄운다(`compose.yaml`의 유일한 서비스).
- `uv run python manage.py migrate`, `uv run python manage.py check`
- `uv run uvicorn --no-proxy-headers workshop.config.asgi:application`: 앱 실행. `/mcp`가 필요하면 `runserver`가 아니라 이것을 쓴다(ASGI 진입점이 `/mcp`를 MCP SDK 앱으로 보낸다). `--no-proxy-headers`는 유지한다. 전달 헤더는 `workshop/config/asgi.py`에서 `TRUSTED_PROXIES`로만 신뢰한다.
- Caddy 뒤에서(BL-01): `deploy/Caddyfile`을 참고한다. `WORKSHOP_ORIGIN`은 외부 https origin, `TRUSTED_PROXIES`는 Caddy 주소로 설정한다. `/healthz`는 앱이 보는 scheme을 알려 준다. `-m proxy` 테스트는 실제 Caddy와 uvicorn을 띄우며, `caddy`가 없으면 건너뛴다.
- `-m cli` 테스트는 버전을 고정한 `skills@1.9.1` CLI를 `npx`로 uvicorn에 실행한다(BL-05. `npx`가 없으면 건너뛰고, 텔레메트리는 항상 끈다). 탐색 목록 항목은 평평한 `skill.zip`을 가리켜야 한다. CLI는 루트에 `SKILL.md`가 없는 ZIP을 무시한다.
- `uv run python manage.py run_worker`: 백그라운드 워커(BL-02). 워커는 선택이다. `WORKER_ENABLED=true`면 요청은 에디션 빌드를 등록만 한다. 꺼져 있으면(Django + PostgreSQL 기본 배포) 빌드 요청이 자기 작업을 `workshop.jobs.worker.run_inline`으로 바로 실행한다. 실행 평가와 외부 훅 전송은 워커가 있어야 한다(`manage.py check`가 `jobs.W001`로 경고). `--once`는 작업 한 건만 처리한다. 테스트에서는 `workshop.jobs.worker.run_pending()`이 대기 작업을 같은 프로세스에서 실행한다.
- 실행 평가(BL-02, `workshop/evaluations`)는 워커 호스트의 일회용 Docker 컨테이너에서 후보를 실행한다. `EVALUATION_ENABLED`로 켜고 `EVALUATION_ALLOWED_IMAGES`로 이미지를 허용한다. `-m docker` 테스트는 Docker 데몬이 필요하고 처음 한 번 `busybox:1.37`을 받으며, 없으면 건너뛴다. 다른 테스트에서는 `workshop.evaluations.runner.set_runner()`로 가짜 실행기를 넣는다.
- `uv run pytest`: 전체 테스트(통합 테스트는 compose PostgreSQL이 떠 있어야 한다). 단일 테스트: `uv run pytest tests/domain/test_digest.py::test_digests_match_fixed_vectors`.
- `uv run ruff check`, `uv run ruff format`
- CI(`.github/workflows/ci.yml`)는 PR, `main` 푸시, `v*` 태그에서 돈다. 작업은 `lint`, `test`(PostgreSQL 18로 전체 테스트, `cli`·`docker` 포함), `e2e`(Caddy와 Chromium으로 `proxy`·`browser`, e2e 테스트가 건너뛰어지면 실패), `image`(`Dockerfile`을 빌드하고 `deploy/smoke-test.sh` 실행. 푸시에서는 나머지 세 작업이 통과한 뒤 `ghcr.io/zerotymer/skill-workshop`에 올림)다.
- 컨테이너 이미지: `docker build -t skill-workshop .` 후 `bash deploy/smoke-test.sh`(이미 있는 이미지는 `IMAGE=<태그> bash deploy/smoke-test.sh`). `deploy/compose.yaml`은 `deploy/.env`(`deploy/.env.example`에서 복사)로 PostgreSQL, 일회성 `migrate`, 앱, Caddy를 띄우고, `--profile worker`가 워커를 더한다. 정적 파일은 WhiteNoise가 내려준다. `STATIC_MANIFEST=true`(이미지에서 켬)는 먼저 `collectstatic`이 필요하므로 개발·테스트에서는 끈다. 루트 `compose.yaml`은 개발용 데이터베이스만 띄운다. 운영자는 `references/DEPLOYMENT_ko.md`(쌍 `DEPLOYMENT.md`)를 따른다: 설치, 첫 관리자, JWT 키, 백업·복원, 업그레이드. `deploy/`나 `Dockerfile`을 바꾸면 가이드의 명령도 계속 맞게 고친다.
- 릴리스: `pyproject.toml`의 `version`을 정하고 `CHANGELOG.md`의 `[Unreleased]` 내용을 새 버전 절로 옮긴 뒤 그 PR을 머지하고, `main`에 `vX.Y.Z` 태그를 푸시한다. 태그와 `pyproject.toml`이 다르면 `image` 작업이 실패하고, 같으면 `X.Y.Z`, `X.Y`, `latest`를 올린다. GitHub 릴리스는 그 `CHANGELOG.md` 절로 만든다. 태그 푸시와 릴리스 생성은 공개 작업이므로 먼저 묻는다.
- 브라우저 테스트(`-m browser`, Playwright Chromium)는 `uv run playwright install chromium`을 한 번 실행하기 전까지 건너뛴다. 스크린샷은 `.output/browser/`에 저장된다. 스크린샷에서 한국어가 제대로 보이려면 호스트에 CJK 글꼴(예: `fonts-noto-cjk`)이 필요하지만, 검증 자체는 글꼴과 무관하다.

`workshop/domain/`은 Django를 import하지 않는다. 어댑터는 스킬, 리비전, 워크스페이스를 `workshop/access/policy.py`로만 찾고(`get_visible_*`는 `NotVisible` → 404, `require`는 `Forbidden` → 403), 권한을 다시 확인하는 `workshop/skills/services.py`와 `workshop/access/services.py`의 서비스를 호출한다. 권한 부여는 호출마다 DB에서 읽으며, 사용자 객체나 세션에 캐시하지 않는다. REST와 MCP는 토큰을 `workshop/oauth/resource.py`로만 검증한다. 발급자와 토큰 audience가 `WORKSHOP_ORIGIN`에서 나오므로 외부 origin으로 설정한다. CI·가져오기 클라이언트는 `manage.py create_service_identity`로 만든다. MCP·CLI 로그인용 기본 공개 클라이언트는 직접 만들지 않고 `migrate`가 만든다(`workshop/oauth/clients.py`). 훅 정의(BL-03)는 `workshop/hooks`에 있다. 외부 전송 대상은 `HOOK_ALLOWED_DESTINATIONS`에 있어야 하고, 시험 실행은 절대 연결을 열지 않는다(테스트가 소켓을 막는다). 전송(BL-04)은 릴리스 트랜잭션 안에서 outbox에 기록하고(`workshop/hooks/delivery.py`) 워커만 보낸다. 에이전트 보고는 서비스 아이덴티티만 `POST /api/events`(`workshop/hooks/observations.py`)로 보낸다. 두 방향은 `HOOK_OUTBOUND_ENABLED`와 `HOOK_INBOUND_ENABLED`로 따로 켠다. `adapters/`의 어댑터를 바꾸면 `workshop/hooks/adapters.py`의 호환표도 함께 고친다. Claude Code 어댑터는 표준 라이브러리만 쓴다. 패키지 ZIP과 에디션 내보내기는 모두 `workshop.domain.archive.write_zip`으로 만들고, 에디션 HTML은 `workshop/editions/render.py`로만 만들며 `validate_export()`를 계속 통과해야 한다. `tests/domain/test_digest.py`의 고정 다이제스트 벡터는 테스트를 통과시키려고 다시 생성하지 않는다. 바꾸면 모든 리비전 ID가 바뀐다. JWT 서명 키는 `JWT_SIGNING_KEY` 또는 `JWT_SIGNING_KEY_FILE`에서 읽고, 둘 다 없으면 `workshop/oauth/keys.py`가 처음 쓸 때 `.keys/`에 생성한다.

## 하네스 명령

- `bash instructions/agent-db.sh timestamp`: `completed.log`에 쓰는 날짜·시간 형식을 출력한다.
- `bash instructions/agent-db.sh instruction-complete <uuid> <summary>`: 로그에 한 줄을 추가하고 데이터베이스를 동기화한다. 파일의 상태를 `DONE`으로 바꾸고 `instructions/.completed/<UUID>.md`로 옮기는 일은 직접 해야 한다.

## 에이전트 하네스

agent-harness-tui는 이 초기 구성만 만들었고 더는 쓰지 않는다. `harness.toml`이나 lock 파일은 없다. 이 절을 직접 편집하고 `CLAUDE.md`와 내용을 맞춘다.

### 경로

- `instructions/`: 진행 중인 작업 지시서.
- `instructions/.completed/<UUID>.md`: 완료된 지시서. 빈 디렉터리는 `.gitkeep`으로 Git에 남긴다.
- `instructions/completed.log`: 완료 로그, 추가만 가능.
- `references/`: 참조 문서.
- `.skills/<id>/`: 스킬 원본 패키지. 관련 주제가 나오면 해당 위치의 `SKILL.md`를 읽는다. 여기에 경로를 적는다고 에이전트가 자동으로 찾는 것은 아니다.
- `.output/`: 생성 산출물. 단방향이며 다시 입력으로 읽지 않는다. Git으로 추적하지 않는다.
- `instructions/agent.db`: 백로그(`backlog` 테이블)와 지시서 상태(`instructions` 테이블). Git으로 추적하지 않는다. `bash instructions/agent-db.sh <command>` 또는 `pwsh -File instructions/agent-db.ps1 <command>`로 관리한다(인자 없이 실행하면 명령 목록이 나오며 `sqlite3` CLI가 필요하다). 완료된 지시서의 기준은 `instructions/completed.log`이다. 스크립트는 이 로그에 한 줄을 추가하기만 하고, 데이터베이스는 로그를 따라 맞춘다. 변경자를 기록하려면 `AGENT_DB_ACTOR`를 설정한다. 스키마는 바꾸지 않는다.

### 지시서

- 지시서 하나당 파일 하나: `instructions/NNNN_short-name.md`. `NNNN`은 `0001`부터 시작하는 4자리 순번이다.
- 지시서는 한국어로만 작성하는 Markdown이며 번역하지 않는다. 영어·한국어 쌍은 참조 문서·스킬·지침 문서에만 적용한다.
- 머리말에는 고정된 UUID와 상태(`TODO`, `IN_PROGRESS`, `DONE`)를 적는다:

  ```markdown
  # 0001 — <title>

  > UUID: <uuid>
  > Status: TODO
  ```

- UUID는 독립된 작업 사본 사이에서도 고유해야 한다. `NNNN`과 로그의 줄 순서는 로컬 순서일 뿐이며, 브랜치 전체의 고유 번호나 전역 시간순이 아니다.
- 지시서는 사용자가 명시적으로 완료라고 할 때만 완료다. 에이전트의 응답이나 세션 종료는 완료가 아니다. 완료 시 상태를 `DONE`으로 바꾸고 파일을 `instructions/.completed/<UUID>.md`로 옮긴 뒤 `instructions/completed.log`에 한 줄을 추가한다.
- 로그 형식: `UUID | summary | datetime with offset`. 예: `2026-11-16 14:00:00 +0900`.
- 로그를 비우거나, 고쳐 쓰거나, 순서·번호를 바꾸지 않는다. 병합 충돌이 나면 이력을 몰래 버리지 말고 사용자에게 드러낸다.

### Git

- 추적: `instructions/`(`instructions/.completed/`와 `instructions/completed.log` 포함), `references/`, `.skills/`, 루트 지침 파일.
- 제외: `.output/`, `.claude/skills/`, `.env`, `.keys/`, `.venv/`, 캐시, `instructions/agent.db`, `instructions/agent.db-wal`, `instructions/agent.db-shm`, `instructions/agent.db-journal`. 인증 정보는 추적 파일에 넣지 않는다.

### 스킬

- Claude Code: 각 스킬을 `.skills/<id>/`에서 `.claude/skills/<id>/`로 복사하며, Claude Code는 그 위치에서 스킬을 찾는다. 복사본이 아니라 `.skills/`를 편집하고, 바꿀 때마다 다시 복사한다. 복사본은 Git으로 추적하지 않는다.
- 아직 프로젝트 스킬이 없다. `~/.claude/skills/`의 사용자 스킬은 개인용이며 이 저장소에 속하지 않는다.

이 지침은 정책을 표현할 뿐이며, 파일 시스템·명령 실행 권한을 그 자체로 강제하지 않는다.
