# 0017 — 운영자 배포 가이드

> UUID: 3a239e02-b570-42c5-a5d0-46d309bc7001
> Status: IN_PROGRESS

## 목표

GHCR에 올라간 이미지와 `deploy/compose.yaml`만으로 Skill Workshop을 운영할 수 있도록, 설치부터 백업·복원·업그레이드까지 다루는 운영자 가이드를 영어·한국어 쌍으로 쓴다. 가이드의 명령은 실제로 실행해서 확인한 것만 적는다.

## 결정

- 문서는 `references/DEPLOYMENT.md`와 `references/DEPLOYMENT_ko.md`이며, 번역 쌍으로 함께 고친다.
- 대상은 `deploy/compose.yaml`(PostgreSQL, 일회성 `migrate`, 앱, Caddy, 선택 워커)이다. 쿠버네티스 같은 다른 실행 환경은 다루지 않는다.
- 운영 환경에서는 `main`이 아닌 릴리스 태그(예: `0.1.0`)를 고정하도록 안내한다.
- 패키지 바이트는 PostgreSQL에 저장되므로, 백업 대상은 데이터베이스와 JWT 서명 키 두 가지다. Caddy 인증서 볼륨은 다시 발급받을 수 있어 선택으로 둔다.

## 작업

1. **가이드 작성** (`references/DEPLOYMENT.md`, `_ko`)
   - 요구 사항: Docker Compose, 공개 DNS 이름, 80·443 포트.
   - 설치: `deploy/.env` 작성(필수 비밀값 생성), 이미지 태그 고정, 시작, 상태 확인(`/healthz`).
   - 첫 관리자와 사용자: `createsuperuser`, 관리 화면에서 사용자 추가, 첫 워크스페이스.
   - JWT 서명 키: 생성 키 볼륨의 의미, 직접 준비한 키를 파일로 넘기는 방법, 키를 잃었을 때의 영향.
   - 선택 기능: 워커(`--profile worker`, `WORKER_ENABLED`), 훅, 실행 평가(워커 호스트의 Docker 필요), 서비스 ID(`create_service_identity`).
   - 백업과 복원: `pg_dump`/`pg_restore`, 키 볼륨 백업, 복원 순서.
   - 업그레이드와 되돌리기: CHANGELOG 확인 → 백업 → 태그 변경 → `pull` → `migrate` → 시작. 마이그레이션 뒤 되돌리기는 백업 복원으로 한다.
   - 문제 해결: 로그, 프록시 신뢰(`scheme`), 호스트 이름 불일치.
2. **배포 예시 정리**
   - `deploy/.env.example`의 이미지 태그 안내를 릴리스 고정 기준으로 맞추고, 가이드를 가리키게 한다.
3. **검증**
   - 가이드의 설치·관리자 생성·백업·복원·업그레이드 명령을 로컬에서 `deploy/compose.yaml`로 실제 실행해 확인한다(`WORKSHOP_SITE=localhost`, Caddy 내부 인증서).
4. **문서 연결**
   - CLAUDE(`_ko`), ARCHITECTURE(`_ko`), `CHANGELOG.md`의 `[Unreleased]`에서 가이드를 가리킨다.

## 완료 기준

- `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`가 통과한다.
- 가이드의 명령을 로컬에서 실행한 결과가 문서와 일치한다(백업에서 복원한 뒤 데이터와 토큰 서명 키가 그대로임).
- 영어·한국어 문서의 절 구성이 같다.
- PR에서 CI가 모두 통과한다.
