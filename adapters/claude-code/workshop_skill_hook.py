#!/usr/bin/env python3
"""Claude Code -> Skill Workshop adapter: report `skill.invoked` (SPEC §10 BL-04).

Run as a Claude Code `PostToolUse` and `PostToolUseFailure` hook on the `Skill` tool.
It reads the hook input on stdin, finds the installed skill directory, computes its
package digest (manifest v1, prefix `skill-package-v1`) and reports the invocation
with a service identity's client credentials.

Sent: skill and revision, outcome (success/error), duration_ms when Claude Code
gives it, and whether a subagent invoked the skill. Never sent: skill arguments,
prompt text, tool output, error text, file contents or credentials.

Python standard library only. It always exits 0 and prints nothing, so a Workshop
outage never blocks the agent; set WORKSHOP_HOOK_DEBUG=1 to see errors on stderr.

Environment:
  WORKSHOP_ORIGIN          e.g. https://workshop.example.com (required)
  WORKSHOP_CLIENT_ID       service identity client (required)
  WORKSHOP_CLIENT_SECRET   service identity secret (required)
  WORKSHOP_SKILL_DIRS      skill roots, os.pathsep-separated
                           (default: <cwd>/.claude/skills, ~/.claude/skills)
  WORKSHOP_HOOK_TIMEOUT    seconds per request (default 5)
"""

import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

CLIENT = "claude-code"
SCHEMA_VERSION = "1"
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NAMESPACE = uuid.UUID("6f1c2b0e-8a43-4c3e-9a51-3d0f8f6a2b17")  # event IDs for this adapter


def package_digest(root: Path) -> str:
    """SPEC §3 manifest v1: prefix + NUL, then per file (sorted by UTF-8 bytes)
    path + NUL + raw SHA-256. Directories and symlinks are not package files."""
    files = {}
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            files[path.relative_to(root).as_posix().encode("utf-8")] = path
    stream = hashlib.sha256(b"skill-package-v1\x00")
    for rel in sorted(files):
        stream.update(rel + b"\x00" + hashlib.sha256(files[rel].read_bytes()).digest())
    return "sha256:" + stream.hexdigest()


def skill_roots(cwd: str) -> list[Path]:
    configured = os.environ.get("WORKSHOP_SKILL_DIRS")
    if configured:
        return [Path(p).expanduser() for p in configured.split(os.pathsep) if p]
    return [Path(cwd) / ".claude" / "skills", Path.home() / ".claude" / "skills"]


def find_skill(name: str, cwd: str) -> Path | None:
    for root in skill_roots(cwd):
        candidate = root / name
        if (candidate / "SKILL.md").is_file():
            return candidate
    return None


def build_event(hook: dict, skill_id: int, workspace_id: int, digest: str) -> dict:
    observations = {
        "outcome": "error" if hook.get("hook_event_name") == "PostToolUseFailure" else "success",
        "subagent": bool(hook.get("agent_id")),
    }
    duration = hook.get("duration_ms")
    if isinstance(duration, int) and not isinstance(duration, bool) and duration >= 0:
        observations["duration_ms"] = duration
    key = f"{hook.get('session_id', '')}:{hook.get('tool_use_id', '')}"
    return {
        "event_id": str(uuid.uuid5(NAMESPACE, key)),  # the same tool use always maps here
        "event_type": "skill.invoked",
        "schema_version": SCHEMA_VERSION,
        "occurred_at": datetime.now(UTC).isoformat(),
        "workspace_id": workspace_id,
        "skill_id": skill_id,
        "package_digest": digest,
        "data": {"client": CLIENT, "observations": observations},
    }


def _request(url: str, *, data=None, headers=None, timeout: float) -> dict:
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("WORKSHOP_ORIGIN must be an http(s) URL")
    request = urllib.request.Request(url, data=data, headers=headers or {})  # noqa: S310
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def report(hook: dict, env=os.environ) -> dict | None:
    """Report one hook input. Returns Workshop's response, or None if not applicable."""
    if hook.get("tool_name") != "Skill":
        return None
    if hook.get("hook_event_name") not in {"PostToolUse", "PostToolUseFailure"}:
        return None
    name = str((hook.get("tool_input") or {}).get("skill", ""))
    if not NAME.match(name):  # plugin skills ("plugin:skill") are not Workshop packages
        return None
    directory = find_skill(name, hook.get("cwd") or os.getcwd())
    if directory is None:
        return None
    origin = env["WORKSHOP_ORIGIN"].rstrip("/")
    timeout = float(env.get("WORKSHOP_HOOK_TIMEOUT", "5"))
    token = _request(
        f"{origin}/o/token/",
        data=urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": env["WORKSHOP_CLIENT_ID"],
                "client_secret": env["WORKSHOP_CLIENT_SECRET"],
                "scope": "skills:read events:write",
                "resource": f"{origin}/api",
            }
        ).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=timeout,
    )["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    skill = _request(f"{origin}/api/skills/{name}", headers=auth, timeout=timeout)
    event = build_event(hook, skill["id"], skill["workspace_id"], package_digest(directory))
    return _request(
        f"{origin}/api/events",
        data=json.dumps(event).encode(),
        headers={**auth, "Content-Type": "application/json"},
        timeout=timeout,
    )


def main() -> int:
    try:
        report(json.load(sys.stdin))
    except Exception as exc:  # noqa: BLE001 - never block the agent
        if os.environ.get("WORKSHOP_HOOK_DEBUG"):
            print(f"workshop hook: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
