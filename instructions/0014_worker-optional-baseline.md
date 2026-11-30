# 0014 — 워커 없이 동작하는 기본 배포(인수 기준 1 정리)

> UUID: eb389f01-2127-4932-8133-d66f8ac16ebb
> Status: IN_PROGRESS

## 목표

SPEC §9 인수 기준 1("Django와 PostgreSQL만으로")과 "백그라운드 워커는 선택 통합"이라는 원칙에 맞춘다. BL-02 이후 에디션 빌드에 워커가 필요해졌으므로, 워커가 없는 기본 배포에서도 빌드가 되게 한다.

## 작업

1. **설정**
   - `WORKER_ENABLED`를 추가한다. 기본값은 false이고, 별도 워커(`manage.py run_worker`)를 돌릴 때 true로 둔다.
2. **빌드 방식**
   - false면 에디션 빌드 요청이 작업을 등록한 뒤 그 작업만 요청 안에서 바로 실행한다. 같은 큐, 같은 핸들러, 같은 재확인을 쓴다.
   - true면 지금처럼 등록만 한다.
3. **큐**
   - `claim`이 특정 작업 하나만 가져올 수 있게 한다. 요청 안에서 실행할 때 다른 작업을 가져가면 안 된다.
4. **시스템 점검 경고**
   - 워커가 꼭 필요한 기능(`EVALUATION_ENABLED`, `HOOK_OUTBOUND_ENABLED`)이 켜져 있는데 `WORKER_ENABLED`가 꺼져 있으면 `manage.py check`가 경고한다.
5. **화면과 문서**
   - 에디터 화면 안내 문구를 설정에 맞춘다.
   - `.env.example`, ARCHITECTURE(`_ko`), CLAUDE(`_ko`), ACCEPTANCE(`_ko`)의 기준 1 항목을 고친다.

## 완료 기준

- `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`가 통과한다.
- 워커 없이 웹 요청만으로 에디션이 빌드되고, 응답 직후에 에디션이 있다. 다른 대기 작업은 실행되지 않는다.
- `WORKER_ENABLED=true`면 요청은 등록만 하고, 기존 워커 테스트가 그대로 통과한다.
- 경고 조건에서 시스템 점검이 경고를 낸다.
