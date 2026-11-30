# SPEC §9 인수 기준 추적표

영어 원문: `ACCEPTANCE.md`. 두 파일은 함께 고친다.

SPEC §9의 기준마다 확인할 수 있는 항목으로 나누고, 각 항목을 증명하는 테스트를 연결했다. 경로는 `tests/` 기준이고, `::` 뒤는 테스트 함수 이름이다. 어떤 항목을 증명하는 테스트를 바꾸면 같은 변경에서 이 표도 고친다(`tests/acceptance/test_traceability.py`가 인용된 테스트가 실제로 있는지 확인한다).

표시: `browser`, `proxy`, `cli`, `docker` 마커 테스트는 해당 도구가 없으면 건너뛴다(`CLAUDE.md` 참고). 모든 항목에는 항상 실행되는 테스트가 하나 이상 있다.

마지막 점검: 지시서 0013(2026-11-30). 그 점검에서 찾은 빈틈을 메운 테스트에는 **(0013)**을 붙였다.

## 1. Django와 PostgreSQL만으로 게시, 한국어 요약, 두 가지 내보내기

| 항목 | 테스트 |
|---|---|
| 중첩된 참조 문서 두 개(`references/guide/setup.md`, `references/api/index.md`)가 있는 패키지를 게시한다 | `editions/conftest.py::published`, `editions/test_m4.py::test_ac1_publish_summarize_and_download_both_exports` |
| 한국어 요약을 추가하고 검토한 뒤 에디션을 빌드·게시한다 | 같은 테스트(`korean_edition`, `publish_edition`) |
| 에이전트 ZIP과 HTML 내보내기를 내려받는다 | 같은 테스트 |
| Django와 PostgreSQL만 쓴다: 워커가 없어도 된다 | 테스트 전체가 compose PostgreSQL만 필요로 한다. `WORKER_ENABLED`가 꺼져 있으면 빌드 요청이 직접 에디션을 빌드한다: `editions/test_build_jobs.py::test_without_a_worker_the_request_builds_the_edition` **(0014)**, `::test_without_a_worker_rechecks_still_apply` **(0014)** |

## 2. 에이전트 ZIP을 다시 가져오면 바이트가 같고 다이제스트도 같다

| 항목 | 테스트 |
|---|---|
| 내려받은 ZIP에 원본 파일이 바이트 단위로 그대로 들어 있다 | `skills/test_flow.py::test_ac2_round_trip_is_byte_identical`, `::test_ac2_manifest_and_files` |
| 풀어낸 파일을 다시 가져오면 다이제스트와 리비전이 같다 | `skills/test_flow.py::test_ac2_round_trip_is_byte_identical` |
| 내려받은 ZIP 바이트를 그대로 다시 가져와도(웹, REST) 다이제스트가 같다 | `acceptance/test_spec9_gaps.py::test_ac2_downloaded_zip_bytes_reimport_unchanged` **(0013)** |
| ZIP 항목 순서, 디렉터리, 메타데이터는 다이제스트에 영향이 없고 줄 끝은 보존된다 | `domain/test_archive.py::test_round_trip_preserves_bytes`, `::test_order_dirs_and_metadata_do_not_change_the_digest`, `domain/test_digest.py::test_line_endings_are_significant` |
| `npx skills`로 설치한 트리가 리비전과 바이트 단위로 같다 | `skills/test_npx_skills_e2e.py::test_npx_skills_lists_and_installs_public_skills` (`cli`) |

## 3. 참조 문서 하나만 바꾸면 새 다이제스트가 나오고, 이전 다이제스트는 원본을 그대로 돌려준다

| 항목 | 테스트 |
|---|---|
| 새 패키지 다이제스트가 발급된다 | `skills/test_flow.py::test_ac3_changed_reference_gets_new_digest_and_old_stays`, `domain/test_digest.py::test_changing_one_reference_changes_the_digest` |
| 이전 다이제스트는 원래 참조 문서를 돌려준다 | `skills/test_flow.py::test_ac3_changed_reference_gets_new_digest_and_old_stays` |
| 다이제스트 알고리즘 고정 벡터 | `domain/test_digest.py::test_digests_match_fixed_vectors` (다시 생성하지 않는다) |

## 4. 한국어 요약만 고치면 에디션 다이제스트만 바뀐다

| 항목 | 테스트 |
|---|---|
| 에이전트 패키지 다이제스트는 그대로이고 에디션 다이제스트는 바뀐다 | `editions/test_m4.py::test_ac4_correcting_a_summary_changes_only_the_edition`, `editions/test_render.py::test_summary_change_changes_edition_digest_only` |
| 두 HTML 에디션 모두 계속 주소로 열 수 있다 | `editions/test_m4.py::test_ac4_correcting_a_summary_changes_only_the_edition`, `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` |

## 5. HTML 내보내기는 상대 링크로 오프라인에서 동작한다

| 항목 | 테스트 |
|---|---|
| 디스크에서 목차, 요약, 두 참조 페이지, 원본 내려받기가 모두 열린다 | `editions/test_m4.py::test_ac5_export_works_offline_from_disk` |
| 네트워크를 끈 실제 브라우저에서도 같다 | `editions/test_m4_browser.py::test_ac5_export_in_offline_browser` (`browser`) |
| 스크립트나 능동 콘텐츠가 없고, 링크는 바꿔 쓰고 정리한다 | `editions/test_render.py::test_links_are_rewritten_and_sanitized`, `::test_validate_export_catches_problems` |

## 6. 잘못된 패키지는 실패하고, 현재 릴리스는 그대로이며, 몰래 덮어쓰지 못한다

| 항목 | 테스트 |
|---|---|
| 없는 로컬 문서를 가리키면 동결이 막혀서 게시될 수 없다 | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen[missing target]`, `domain/test_links.py::test_check_links_reports_missing_and_accepts_directories` |
| 경로 탈출은 링크와 ZIP 항목 모두에서 거부된다 | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen[leaves the package]`, `::test_ac6_path_traversal_is_rejected_at_import`, `domain/test_links.py::test_resolve_local_rejects_escapes`, `domain/test_paths.py::test_invalid_paths`, `domain/test_archive.py::test_bad_entry_names_are_rejected` |
| 현재 릴리스는 계속 쓸 수 있다 | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen`, `::test_ac6_path_traversal_is_rejected_at_import` |
| 동시에 게시해도 더 새로운 릴리스를 몰래 덮어쓰지 못한다 | `skills/test_flow.py::test_ac6_stale_publish_is_a_conflict`, `skills/test_concurrency.py::test_two_publishers_with_the_same_expected_release` |

## 7. 롤백하면 카탈로그, 에이전트 내려받기, 리더 에디션이 복원된 리비전을 따른다

| 항목 | 테스트 |
|---|---|
| 카탈로그와 스킬 화면이 복원된 리비전을 보여 준다 | `skills/test_flow.py::test_ac7_rollback_restores_catalog_download_and_manifest` |
| 에이전트 내려받기가 복원된 패키지다 | 같은 테스트, 그리고 `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` |
| 제공되는 리더 에디션이 복원된 리비전의 것이다(웹, REST) | `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` **(0013)** |
| MCP도 복원된 리비전을 가리킨다 | `mcp/test_m6.py::test_rollback_resolves_to_the_restored_revision` **(0013)** |

## 8. Reader는 초안을 보지 못하고 비공개 URL을 추측해도 열 수 없으며, 마지막 권한을 빼면 이전 링크도 막힌다

| 항목 | 테스트 |
|---|---|
| Reader는 게시된 콘텐츠만 보고 초안과 후보는 보지 못한다 | `access/test_m3.py::test_ac8_reader_sees_published_but_not_drafts_or_candidates`, `acceptance/test_spec9_gaps.py::test_ac8_reader_cannot_reach_candidate_content_or_editions` **(0013)**, `editions/test_m4.py::test_reader_cannot_see_unpublished_edition`, `mcp/test_m6.py::test_reader_sees_published_only` |
| 비공개 스킬의 매니페스트, 파일, 아카이브 URL을 추측하면 404다(웹) | `access/test_m3.py::test_ac8_private_skill_is_404_for_guessed_urls` |
| 에디션 자산과 내보내기, CLI 아카이브(`skill.zip`), REST도 같다 | `acceptance/test_spec9_gaps.py::test_ac8_guessed_urls_fail_on_every_interface` **(0013)** |
| MCP도 같다 | `mcp/test_m6.py::test_outsider_sees_nothing_until_public` |
| 마지막 읽기 권한을 빼면 다음 요청부터 이전 링크가 막힌다 | `access/test_m3.py::test_ac8_revoking_last_read_grant_denies_historical_links`, `acceptance/test_spec9_gaps.py::test_ac8_last_grant_removal_denies_historical_links_everywhere` **(0013)**, `mcp/test_m6.py::test_revocation_applies_to_the_next_call` |

## 9. 직무 분리

| 항목 | 테스트 |
|---|---|
| Reviewer 역할도 가진 Author는 자기가 고친 것을 승인하지 못한다 | `access/test_m3.py::test_ac9_author_who_is_reviewer_cannot_approve_own_edit`, `::test_ac9_contributor_tracking_covers_changes_and_deletions`, `::test_ac9_approval_by_later_contributor_is_invalid_at_publish` |
| 요약, 에디션, 훅 버전도 같다 | `editions/test_m4.py::test_writer_cannot_approve_own_summary_or_edition`, `hooks/test_bl03.py::test_author_who_is_also_reviewer_cannot_approve_own_version` |
| 다이제스트 A의 승인으로 바뀐 다이제스트 B를 게시할 수 없다 | `access/test_m3.py::test_ac9_approval_of_a_cannot_publish_b` |
| 범위가 제한된 가져오기 아이덴티티는 게시할 수 없다 | `access/test_m3.py::test_ac9_import_only_identity_cannot_publish`, `oauth/test_m5.py::test_ac14_ci_client_gets_tokens_without_a_user`, `::test_service_identity_never_publishes_even_with_a_maintainer_grant` |

## 10. 범위가 정해진 권한과 팀 권한 회수

| 항목 | 테스트 |
|---|---|
| 스킬 범위 권한은 그 스킬만 보여 준다 | `access/test_m3.py::test_ac10_skill_scoped_grant_reveals_only_that_skill` |
| 팀 역할을 회수하면, 다른 권한이 허용하지 않는 한 접근이 사라진다 | `access/test_m3.py::test_ac10_revoking_team_role_keeps_other_grants`, `::test_ac10_removing_team_member_removes_access` |

## 11. 공개 릴리스와 철회

| 항목 | 테스트 |
|---|---|
| 게시만으로는 비공개가 유지된다 | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal`, `::test_new_revisions_start_private_and_history_hides_them`, `skills/test_discovery.py::test_private_releases_are_not_listed` |
| 명시적으로 공개하면 익명 사용자가 리비전과 파일을 읽는다: 웹과 REST | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal` |
| 리더 에디션, CLI 아카이브, 디스커버리 인덱스도 같다 | `acceptance/test_spec9_gaps.py::test_ac11_public_release_and_withdrawal_cover_editions_and_cli` **(0013)**, `skills/test_discovery.py::test_public_release_entry_matches_the_served_archive` |
| MCP도 같다(토큰만 있으면 누구나) | `mcp/test_m6.py::test_outsider_sees_nothing_until_public`, `::test_any_account_reads_public_skills_through_the_default_client` |
| 철회하면 고정 링크를 포함해 익명 접근이 막힌다: 웹과 REST | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal` |
| 철회하면 에디션, CLI 아카이브, 디스커버리도 막힌다 | `acceptance/test_spec9_gaps.py::test_ac11_public_release_and_withdrawal_cover_editions_and_cli` **(0013)**, `skills/test_discovery.py::test_withdrawal_removes_the_entry_on_the_next_request` |
| 철회하면 MCP의 고정 읽기도 막힌다 | `mcp/test_m6.py::test_outsider_sees_nothing_until_public` **(0013)** |

## 12. MCP 디스커버리, PKCE, 리소스 바인딩

| 항목 | 테스트 |
|---|---|
| MCP URL과 클라이언트 ID만으로 발급자를 찾고, PKCE로 인가받고, MCP 전용 토큰을 받아 참조 문서를 읽는다 | `mcp/test_m6.py::test_ac12_discovery_pkce_and_read_from_only_the_mcp_url` |
| 잘못된 verifier나 바뀐 resource로는 교환이 실패한다 | `mcp/test_m6.py::test_ac12_wrong_verifier_or_changed_resource_fails_exchange`, `oauth/test_m5.py::test_ac12_wrong_verifier_fails_exchange`, `::test_ac12_changed_resource_fails_exchange` |
| 만료된 토큰이나 REST 전용 토큰은 MCP에서 실패한다 | `mcp/test_m6.py::test_ac12_rest_only_and_expired_tokens_fail_at_mcp`, `oauth/test_m5.py::test_ac12_mcp_token_fails_at_rest` |
| 리버스 프록시 뒤에서도 같다 | `proxy/test_caddy_e2e.py::test_bl01_everything_through_caddy` (`proxy`) |

## 13. 범위, 실시간 권한 확인, 브라우저 내려받기

| 항목 | 테스트 |
|---|---|
| 범위가 제한된 토큰은 승인·게시하지 못한다 | `oauth/test_m5.py::test_ac13_scope_limited_token_cannot_approve_or_publish`, `::test_ac13_full_scopes_follow_roles`, `mcp/test_m6.py::test_token_without_read_scope_is_403` |
| 마지막 역할을 빼면 JWT가 아직 유효해도 다음 요청이 거부된다 | `oauth/test_m5.py::test_ac13_removing_last_role_denies_next_request`, `acceptance/test_spec9_gaps.py::test_ac8_last_grant_removal_denies_historical_links_everywhere`, `mcp/test_m6.py::test_revocation_applies_to_the_next_call` |
| 유효한 세션과 읽기 권한이 있으면 브라우저 내려받기는 계속 된다 | `oauth/test_m5.py::test_ac13_browser_downloads_still_use_the_session` |

## 14. 갱신 토큰 교체와 CI 클라이언트

| 항목 | 테스트 |
|---|---|
| 대화형 갱신은 토큰을 교체하고 재사용을 탐지한다 | `oauth/test_m5.py::test_ac14_refresh_rotates_and_detects_reuse` |
| CI 클라이언트는 사용자 개입 없이 토큰을 받고, 서비스 권한을 넘지 못한다 | `oauth/test_m5.py::test_ac14_ci_client_gets_tokens_without_a_user`, `::test_service_identity_never_publishes_even_with_a_maintainer_grant` |
