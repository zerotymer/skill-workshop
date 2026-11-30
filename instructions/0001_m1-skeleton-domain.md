# 0001 — M1 프로젝트 골격과 도메인 다이제스트

> UUID: 80f0822d-7bb9-4280-a9a2-2c4e38801bfc
> Status: TODO

## 목표

`references/ARCHITECTURE_ko.md` §9의 M1을 구현한다. 이후 마일스톤이 올라설 Django 프로젝트 골격과 개발 환경을 만들고, SPEC §2·§3의 도메인 규칙을 Django와 독립된 순수 Python으로 구현한다.

## 작업

1. **개발 환경**
   - `uv` 프로젝트를 만들고 Django, Django REST Framework, Django OAuth Toolkit, psycopg, `pytest`, `pytest-django`, `ruff`를 추가한다. 착수할 때 Python 3.14와 각 라이브러리의 지원 버전을 확인하고, 맞지 않으면 사용자에게 알린다.
   - PostgreSQL만 띄우는 `compose.yaml`을 만든다.
   - `.env.example`을 만든다. DB 접속 정보와 `JWT_SIGNING_KEY`, `JWT_SIGNING_KEY_FILE`을 넣되 값은 비워 둔다.
2. **Django 골격**
   - ASGI로 실행한다.
   - 앱 `accounts`, `skills`, `editions`, `access`, `web`, `api`, `mcp`, `oauth`는 빈 상태로 등록한다.
   - 설정은 `.env`에서 읽는다.
3. **`domain/`** (Django import 금지)
   - 경로 검증: `/` 구분자, NFC, NUL·빈·`.`·`..` 구간 거부, 절대 경로 거부, 대소문자 충돌 거부.
   - manifest v1 다이제스트: 접두어 `skill-package-v1` + NUL. 경로는 부호 없는 UTF-8 바이트 순으로 정렬하고, 경로 + NUL + 원본 SHA-256 32바이트를 이어 붙인다. 결과는 `sha256:<소문자 hex>` 형식이다.
   - edition v1 다이제스트: 같은 알고리즘에 접두어 `skill-edition-v1`.
   - ZIP 읽기: 압축 해제 크기와 파일 수 한도, 링크 항목 거부, 원본 바이트 보존, 빈 디렉터리·순서·권한·타임스탬프 무시.
4. **서명 키 로딩** (`references/ARCHITECTURE_ko.md` §4 서명 키)
   - `JWT_SIGNING_KEY`, 그다음 `JWT_SIGNING_KEY_FILE` 순으로 읽는다.
   - 둘 다 없으면 RS256 키를 생성해 `.keys/jwt-signing.pem`(0600)에 배타적 생성으로 저장하고, 이후에는 재사용하면서 경고를 남긴다.
   - JWKS용 공개 키와 RFC 7638 `kid`를 계산하는 함수까지만 만든다. 토큰 발급은 M5에서 한다.
5. **Git과 지침**
   - `.gitignore`에 `.env`, `.keys/`, 가상 환경, 캐시를 추가한다.
   - `CLAUDE.md`·`CLAUDE_ko.md`에 실행, 테스트, 단일 테스트 실행, 린트 명령을 추가하고 Git 제외 목록을 갱신한다.

## 완료 기준

- `uv run pytest`와 `uv run ruff check`가 통과한다.
- 다이제스트 단위 테스트:
  - 고정 테스트 벡터로 결과가 정확히 일치한다.
  - 같은 트리를 ZIP 순서만 바꿔 넣으면 같은 다이제스트가 나온다(인수 기준 2의 도메인 부분).
  - 참조 파일 하나만 바꾸면 다이제스트가 달라진다(인수 기준 3의 도메인 부분).
  - 줄 끝만 달라도 다이제스트가 달라진다.
- 경로 검증과 ZIP 한도 테스트에서 traversal, 링크, 대소문자 충돌, 한도 초과가 모두 거부된다.
- 서명 키 테스트:
  - 환경 변수의 키를 우선 사용한다.
  - 키가 없으면 한 번만 생성하고 재사용한다.
  - 동시에 생성해도 키가 하나만 남는다.
- `docker compose up`으로 띄운 PostgreSQL에 `manage.py migrate`가 성공한다.

## 범위 밖

모델, 서비스, 화면, API, OAuth 토큰 발급, MCP. 이 작업들은 M2 이후에 한다.
