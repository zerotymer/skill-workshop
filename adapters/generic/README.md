# Generic adapter: `skill.invoked`

For a client without a dedicated adapter, but with some hook that can run a command.
Fill `sample-event.json` with the skill's `id` and `workspace_id` (from
`GET /api/skills/{name}`), the installed package digest and a fresh UUID `event_id`,
then run `report.sh event.json`.

The generic client supports no observations: outcome, duration and subagent appear as
unavailable. Setup (service identity, `HOOK_INBOUND_ENABLED`) is the same as for the
Claude Code adapter; see `../claude-code/README.md`.
