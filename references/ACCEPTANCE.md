# SPEC §9 acceptance traceability

Korean translation: `ACCEPTANCE_ko.md`. Change both together.

Each SPEC §9 criterion is split into checkable clauses, and each clause is mapped to the tests that prove it. Paths are relative to `tests/`, and `::` names a test function. When a test that proves a clause changes, update this table in the same change (`tests/acceptance/test_traceability.py` checks that every cited test exists).

Markers: tests marked `browser`, `proxy`, `cli` or `docker` are skipped when their tool is missing (see `CLAUDE.md`). Every clause also has at least one test that always runs.

Last audit: instruction 0013 (2026-11-30). Tests that close gaps found by that audit are marked **(0013)**.

## 1. Django and PostgreSQL alone: publish, Korean summary, both exports

| Clause | Tests |
|---|---|
| Publish a package with two nested references (`references/guide/setup.md`, `references/api/index.md`) | `editions/conftest.py::published`, `editions/test_m4.py::test_ac1_publish_summarize_and_download_both_exports` |
| Add a Korean summary, review it, build and publish the edition | same test (`korean_edition`, `publish_edition`) |
| Download the agent ZIP and the HTML export | same test |
| Django and PostgreSQL only: no worker needed | The suite needs only the compose PostgreSQL. Without `WORKER_ENABLED` the build request builds the edition itself: `editions/test_build_jobs.py::test_without_a_worker_the_request_builds_the_edition` **(0014)**, `::test_without_a_worker_rechecks_still_apply` **(0014)** |

## 2. Re-importing the agent ZIP is byte-identical with the same digest

| Clause | Tests |
|---|---|
| The downloaded ZIP contains each source file byte for byte | `skills/test_flow.py::test_ac2_round_trip_is_byte_identical`, `::test_ac2_manifest_and_files` |
| Re-importing the unpacked files gives the same digest and the same revision | `skills/test_flow.py::test_ac2_round_trip_is_byte_identical` |
| Re-importing the downloaded ZIP bytes unchanged (web and REST) gives the same digest | `acceptance/test_spec9_gaps.py::test_ac2_downloaded_zip_bytes_reimport_unchanged` **(0013)** |
| Archive order, directories and metadata do not affect the digest; line endings are kept | `domain/test_archive.py::test_round_trip_preserves_bytes`, `::test_order_dirs_and_metadata_do_not_change_the_digest`, `domain/test_digest.py::test_line_endings_are_significant` |
| An installed tree (`npx skills`) matches the revision byte for byte | `skills/test_npx_skills_e2e.py::test_npx_skills_lists_and_installs_public_skills` (`cli`) |

## 3. Changing one reference creates a new digest; the old one still serves the original

| Clause | Tests |
|---|---|
| A new package digest is issued | `skills/test_flow.py::test_ac3_changed_reference_gets_new_digest_and_old_stays`, `domain/test_digest.py::test_changing_one_reference_changes_the_digest` |
| The previous digest still returns the original reference | `skills/test_flow.py::test_ac3_changed_reference_gets_new_digest_and_old_stays` |
| Digest algorithm fixed vectors | `domain/test_digest.py::test_digests_match_fixed_vectors` (never regenerate) |

## 4. Correcting only a Korean summary changes only the edition digest

| Clause | Tests |
|---|---|
| The agent package digest is unchanged and the edition digest changes | `editions/test_m4.py::test_ac4_correcting_a_summary_changes_only_the_edition`, `editions/test_render.py::test_summary_change_changes_edition_digest_only` |
| Both HTML editions remain addressable | `editions/test_m4.py::test_ac4_correcting_a_summary_changes_only_the_edition`, `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` |

## 5. The HTML export works offline through relative links

| Clause | Tests |
|---|---|
| Index, summary, both reference pages and original downloads resolve on disk | `editions/test_m4.py::test_ac5_export_works_offline_from_disk` |
| Same, in a real browser with the network disabled | `editions/test_m4_browser.py::test_ac5_export_in_offline_browser` (`browser`) |
| No scripts or active content; links are rewritten and sanitized | `editions/test_render.py::test_links_are_rewritten_and_sanitized`, `::test_validate_export_catches_problems` |

## 6. Invalid packages fail; the current release stays; no silent overwrite

| Clause | Tests |
|---|---|
| A missing local document blocks freezing, so it can never be published | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen[missing target]`, `domain/test_links.py::test_check_links_reports_missing_and_accepts_directories` |
| Path traversal is rejected, both in links and in ZIP entries | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen[leaves the package]`, `::test_ac6_path_traversal_is_rejected_at_import`, `domain/test_links.py::test_resolve_local_rejects_escapes`, `domain/test_paths.py::test_invalid_paths`, `domain/test_archive.py::test_bad_entry_names_are_rejected` |
| The current release stays available | `skills/test_flow.py::test_ac6_invalid_package_is_not_frozen`, `::test_ac6_path_traversal_is_rejected_at_import` |
| Concurrent publishers cannot overwrite a newer release silently | `skills/test_flow.py::test_ac6_stale_publish_is_a_conflict`, `skills/test_concurrency.py::test_two_publishers_with_the_same_expected_release` |

## 7. Rollback: catalog, agent download and reader editions follow the restored revision

| Clause | Tests |
|---|---|
| The catalog and skill page show the restored revision | `skills/test_flow.py::test_ac7_rollback_restores_catalog_download_and_manifest` |
| The agent download is the restored package | same test, and `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` |
| Available reader editions resolve to the restored revision (web and REST) | `acceptance/test_spec9_gaps.py::test_ac7_rollback_resolves_reader_editions_to_the_restored_revision` **(0013)** |
| MCP resolves to the restored revision | `mcp/test_m6.py::test_rollback_resolves_to_the_restored_revision` **(0013)** |

## 8. Readers cannot see drafts or guess private URLs; removing the last grant denies historical links

| Clause | Tests |
|---|---|
| A Reader sees published content but not drafts or candidates | `access/test_m3.py::test_ac8_reader_sees_published_but_not_drafts_or_candidates`, `acceptance/test_spec9_gaps.py::test_ac8_reader_cannot_reach_candidate_content_or_editions` **(0013)**, `editions/test_m4.py::test_reader_cannot_see_unpublished_edition`, `mcp/test_m6.py::test_reader_sees_published_only` |
| Guessed manifest, file and archive URLs of a private skill return 404 (web) | `access/test_m3.py::test_ac8_private_skill_is_404_for_guessed_urls` |
| The same for edition assets and exports, the CLI archive (`skill.zip`) and REST | `acceptance/test_spec9_gaps.py::test_ac8_guessed_urls_fail_on_every_interface` **(0013)** |
| The same over MCP | `mcp/test_m6.py::test_outsider_sees_nothing_until_public` |
| Removing the last read grant denies the next request to a historical link | `access/test_m3.py::test_ac8_revoking_last_read_grant_denies_historical_links`, `acceptance/test_spec9_gaps.py::test_ac8_last_grant_removal_denies_historical_links_everywhere` **(0013)**, `mcp/test_m6.py::test_revocation_applies_to_the_next_call` |

## 9. Separation of duties

| Clause | Tests |
|---|---|
| An Author who is also a Reviewer cannot approve their own edit | `access/test_m3.py::test_ac9_author_who_is_reviewer_cannot_approve_own_edit`, `::test_ac9_contributor_tracking_covers_changes_and_deletions`, `::test_ac9_approval_by_later_contributor_is_invalid_at_publish` |
| The same for summaries, editions and hook versions | `editions/test_m4.py::test_writer_cannot_approve_own_summary_or_edition`, `hooks/test_bl03.py::test_author_who_is_also_reviewer_cannot_approve_own_version` |
| Approval of digest A cannot publish changed digest B | `access/test_m3.py::test_ac9_approval_of_a_cannot_publish_b` |
| A scoped import identity cannot publish | `access/test_m3.py::test_ac9_import_only_identity_cannot_publish`, `oauth/test_m5.py::test_ac14_ci_client_gets_tokens_without_a_user`, `::test_service_identity_never_publishes_even_with_a_maintainer_grant` |

## 10. Scoped grants and team revocation

| Clause | Tests |
|---|---|
| A skill-scoped grant reveals only that skill | `access/test_m3.py::test_ac10_skill_scoped_grant_reveals_only_that_skill` |
| Revoking a team role removes access unless another grant still permits it | `access/test_m3.py::test_ac10_revoking_team_role_keeps_other_grants`, `::test_ac10_removing_team_member_removes_access` |

## 11. Public release and withdrawal

| Clause | Tests |
|---|---|
| Publishing alone keeps a revision private | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal`, `::test_new_revisions_start_private_and_history_hides_them`, `skills/test_discovery.py::test_private_releases_are_not_listed` |
| After an explicit public release, anonymous users read the revision and its files: web and REST | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal` |
| Same for reader editions, the CLI archive and the discovery index | `acceptance/test_spec9_gaps.py::test_ac11_public_release_and_withdrawal_cover_editions_and_cli` **(0013)**, `skills/test_discovery.py::test_public_release_entry_matches_the_served_archive` |
| Same over MCP (any token holder) | `mcp/test_m6.py::test_outsider_sees_nothing_until_public`, `::test_any_account_reads_public_skills_through_the_default_client` |
| Withdrawal closes anonymous access, including pinned links: web and REST | `oauth/test_m5.py::test_ac11_public_release_and_withdrawal` |
| Withdrawal also closes editions, the CLI archive and discovery | `acceptance/test_spec9_gaps.py::test_ac11_public_release_and_withdrawal_cover_editions_and_cli` **(0013)**, `skills/test_discovery.py::test_withdrawal_removes_the_entry_on_the_next_request` |
| Withdrawal also closes pinned MCP reads | `mcp/test_m6.py::test_outsider_sees_nothing_until_public` **(0013)** |

## 12. MCP discovery, PKCE and resource binding

| Clause | Tests |
|---|---|
| From the MCP URL and a client ID: discover the issuer, authorize with PKCE, get an MCP-bound token, read a reference | `mcp/test_m6.py::test_ac12_discovery_pkce_and_read_from_only_the_mcp_url` |
| A wrong verifier or a changed resource fails the exchange | `mcp/test_m6.py::test_ac12_wrong_verifier_or_changed_resource_fails_exchange`, `oauth/test_m5.py::test_ac12_wrong_verifier_fails_exchange`, `::test_ac12_changed_resource_fails_exchange` |
| An expired or REST-only token fails at MCP | `mcp/test_m6.py::test_ac12_rest_only_and_expired_tokens_fail_at_mcp`, `oauth/test_m5.py::test_ac12_mcp_token_fails_at_rest` |
| The same behind the reverse proxy | `proxy/test_caddy_e2e.py::test_bl01_everything_through_caddy` (`proxy`) |

## 13. Scopes, live grants and browser downloads

| Clause | Tests |
|---|---|
| A scope-limited token cannot approve or publish | `oauth/test_m5.py::test_ac13_scope_limited_token_cannot_approve_or_publish`, `::test_ac13_full_scopes_follow_roles`, `mcp/test_m6.py::test_token_without_read_scope_is_403` |
| Removing a subject's last role denies the next request, even with an unexpired JWT | `oauth/test_m5.py::test_ac13_removing_last_role_denies_next_request`, `acceptance/test_spec9_gaps.py::test_ac8_last_grant_removal_denies_historical_links_everywhere`, `mcp/test_m6.py::test_revocation_applies_to_the_next_call` |
| Browser downloads still work with a valid session and read access | `oauth/test_m5.py::test_ac13_browser_downloads_still_use_the_session` |

## 14. Refresh rotation and CI clients

| Clause | Tests |
|---|---|
| Interactive refresh rotates tokens and detects reuse | `oauth/test_m5.py::test_ac14_refresh_rotates_and_detects_reuse` |
| A CI client gets a token without user interaction and cannot exceed its service grant | `oauth/test_m5.py::test_ac14_ci_client_gets_tokens_without_a_user`, `::test_service_identity_never_publishes_even_with_a_maintainer_grant` |
