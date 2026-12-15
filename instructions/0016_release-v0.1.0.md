# 0016 — 첫 릴리스 v0.1.0

> UUID: 2c3571eb-6cb9-404b-9ae4-e0a81aaf3acc
> Status: IN_PROGRESS

## 목표

M1–M6, BL-01–05, 컨테이너 이미지(0015)까지 끝난 현재 `main`을 첫 버전 `v0.1.0`으로 내보낸다. 태그 하나로 GHCR에 `0.1.0`, `0.1`, `latest` 이미지가 올라가고, GitHub 릴리스에 변경 내역이 남게 한다.

## 결정

- 버전의 기준은 `pyproject.toml`의 `version`이다. 태그 `vX.Y.Z`는 이 값과 같아야 하며, 다르면 CI가 이미지를 푸시하지 않고 실패한다.
- 변경 내역은 저장소 루트의 `CHANGELOG.md`(영어, Keep a Changelog 형식) 하나로 관리하고, GitHub 릴리스 본문은 그 버전 절을 그대로 쓴다.
- 태그 푸시와 GitHub 릴리스 생성은 외부에 공개되는 작업이므로 사용자가 확인한 뒤에만 한다.

## 작업

1. **사전 확인**
   - `main` 푸시로 올라간 `ghcr.io/zerotymer/skill-workshop:main`을 받아 `deploy/smoke-test.sh`로 확인한다.
2. **버전 검사**
   - `ci.yml`의 `image` 작업에서 태그 실행일 때 태그 버전과 `pyproject.toml` 버전이 같은지 확인하고, 다르면 빌드 전에 실패시킨다.
3. **변경 내역**
   - `CHANGELOG.md`에 `0.1.0` 절을 쓴다: 마일스톤과 백로그별 주요 기능, 기본 배포 단위, 선택 통합, 알려진 제한.
4. **문서**
   - CLAUDE(`_ko`)에 릴리스 절차(버전 올리기 → CHANGELOG → PR 머지 → 태그 푸시 → 릴리스)를 적는다.
5. **릴리스** (사용자 확인 후)
   - 머지된 `main`에 `v0.1.0` 태그를 푸시하고, CI가 GHCR에 `0.1.0`·`0.1`·`latest`를 올렸는지 확인한다.
   - `CHANGELOG.md`의 `0.1.0` 절로 GitHub 릴리스를 만든다.

## 완료 기준

- `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`가 통과한다.
- PR에서 CI가 모두 통과한다.
- `v0.1.0` 태그의 CI가 통과하고, `ghcr.io/zerotymer/skill-workshop:0.1.0`이 스모크 테스트를 통과한다.
- GitHub 릴리스 `v0.1.0`이 있다.
