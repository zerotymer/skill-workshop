# Claude Code adapter: `skill.invoked`

Reports each use of a Workshop skill in Claude Code to Skill Workshop (SPEC §10 BL-04).
An administrator enables it explicitly; nothing is reported until the hook is installed.

## What is reported

| Field | Source |
| --- | --- |
| `skill_id`, `workspace_id` | `GET /api/skills/{name}` for the invoked skill |
| `package_digest` | computed from the installed skill directory (manifest v1) |
| `outcome` | `success` for `PostToolUse`, `error` for `PostToolUseFailure` |
| `duration_ms` | Claude Code's `duration_ms`, when present |
| `subagent` | whether `agent_id` is present |

Not sent: skill arguments, prompt text, tool output, error text, file contents and credentials.
The event ID is derived from the session and tool-use IDs, so a repeated hook run is
recorded once.

## Setup

1. On the server, set `HOOK_INBOUND_ENABLED=true`.
2. Create a revocable service identity with a role on the skills it reports:

   ```sh
   uv run python manage.py create_service_identity claude-code-reporter \
     --workspace <slug> --role reader --granted-by <owner>
   ```

   Revoke it with `uv run python manage.py revoke_service_identity claude-code-reporter`.
3. On the agent machine (Python 3.11+), set `WORKSHOP_ORIGIN`, `WORKSHOP_CLIENT_ID` and
   `WORKSHOP_CLIENT_SECRET` in the environment Claude Code runs in.
4. Merge `settings.example.json` into `.claude/settings.json` (project) or
   `~/.claude/settings.json` (user), with the real path to `workshop_skill_hook.py`.

Skills are looked up in `<cwd>/.claude/skills/<name>` and `~/.claude/skills/<name>`
(override with `WORKSHOP_SKILL_DIRS`). Plugin skills (`plugin:skill`) and skills that
are not installed there are ignored. The script always exits 0 and prints nothing;
set `WORKSHOP_HOOK_DEBUG=1` to see errors.

## Files

- `workshop_skill_hook.py`: the hook (standard library only)
- `settings.example.json`: hook configuration
- `sample-input.json`: a Claude Code hook input, used by the fixture test
- `sample-event.json`: the event the adapter sends

The fixture test is `tests/hooks/test_bl04_adapters.py`.
