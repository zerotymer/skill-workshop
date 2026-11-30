"""Disposable execution environments for evaluations (SPEC §10 BL-02).

`DockerRunner` starts one container per attempt:

- no network, read-only root filesystem, every capability dropped,
  no-new-privileges, an unprivileged user, memory, PID and CPU limits;
- the candidate package mounted read-only at /skill, and a small tmpfs at /tmp;
- `--pull never`: only images the operator has already pulled can run;
- an environment holding only the job ID and digest: no Workshop credentials.

Each container is labelled with its job, so a worker that takes over a job removes
the containers a dead worker left behind before it starts again. Output is kept up
to a byte limit; a final line `WORKSHOP_RESULT {...}` is parsed as the result.
"""

import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

RESULT_PREFIX = "WORKSHOP_RESULT "
LABEL = "workshop.evaluation.job"
UNPRIVILEGED = "65534:65534"
PIDS_LIMIT = 128
TMPFS = "/tmp:rw,size=64m,mode=1777"  # noqa: S108 - a tmpfs inside the container


class RunnerError(RuntimeError):
    """The environment could not run the evaluation (retryable)."""


@dataclass(frozen=True)
class RunSpec:
    job_id: int
    attempt: int
    digest: str
    image: str
    command: list[str]
    timeout_seconds: int
    memory_mb: int
    package_dir: Path


@dataclass
class RunResult:
    exit_code: int | None
    output: str
    truncated: bool = False
    timed_out: bool = False
    result: dict | None = field(default=None)

    @property
    def outcome(self) -> str:
        if self.timed_out:
            return "timeout"
        return "passed" if self.exit_code == 0 else "failed"

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "output": self.output,
            "output_truncated": self.truncated,
            "result": self.result,
        }


def parse_result(output: str) -> dict | None:
    lines = output.rstrip("\n").splitlines()
    if not lines or not lines[-1].startswith(RESULT_PREFIX):
        return None
    try:
        value = json.loads(lines[-1][len(RESULT_PREFIX) :])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _read_capped(stream, limit: int, sink: dict) -> None:
    """Keep the first `limit` bytes, drain (and drop) the rest."""
    kept = bytearray()
    truncated = False
    while chunk := stream.read(8192):
        room = limit - len(kept)
        if room > 0:
            kept += chunk[:room]
        if len(chunk) > room:
            truncated = True
    sink["data"], sink["truncated"] = bytes(kept), truncated


class DockerRunner:
    def __init__(self, docker: str = "docker", max_output_bytes: int = 65536):
        self.docker = docker
        self.max_output_bytes = max_output_bytes

    def container_name(self, spec: RunSpec) -> str:
        return f"workshop-eval-{spec.job_id}-{spec.attempt}"

    def command(self, spec: RunSpec) -> list[str]:
        memory = f"{spec.memory_mb}m"
        return [
            self.docker,
            "run",
            "--rm",
            "--name",
            self.container_name(spec),
            "--label",
            f"{LABEL}={spec.job_id}",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            UNPRIVILEGED,
            "--memory",
            memory,
            "--memory-swap",
            memory,
            "--pids-limit",
            str(PIDS_LIMIT),
            "--cpus",
            "1",
            "--tmpfs",
            TMPFS,
            "--mount",
            f"type=bind,source={spec.package_dir},target=/skill,readonly",
            "--workdir",
            "/skill",
            "--env",
            f"WORKSHOP_EVAL_JOB={spec.job_id}",
            "--env",
            f"WORKSHOP_EVAL_DIGEST={spec.digest}",
            "--entrypoint",
            spec.command[0],
            spec.image,
            *spec.command[1:],
        ]

    def _docker(self, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
        # No shell; the image and command come from an allow-listed profile.
        return subprocess.run(  # noqa: S603
            [self.docker, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_host_env(),
        )

    def cleanup(self, job_id: int) -> list[str]:
        """Remove any container left from earlier attempts of this job."""
        listed = self._docker("ps", "-aq", "--filter", f"label={LABEL}={job_id}")
        ids = listed.stdout.split()
        if ids:
            self._docker("rm", "-f", *ids)
        return ids

    def run(self, spec: RunSpec) -> RunResult:
        self.cleanup(spec.job_id)
        try:
            process = subprocess.Popen(  # noqa: S603 - no shell, see above
                self.command(spec),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=_host_env(),
            )
        except OSError as exc:
            raise RunnerError(f"cannot start docker: {exc}") from exc
        sink: dict = {}
        reader = threading.Thread(
            target=_read_capped, args=(process.stdout, self.max_output_bytes, sink), daemon=True
        )
        reader.start()
        timed_out = False
        try:
            process.wait(timeout=spec.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._docker("kill", self.container_name(spec))
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        reader.join(timeout=30)
        output = sink.get("data", b"").decode("utf-8", "replace")
        code = process.returncode
        if not timed_out and code == 125:  # docker itself failed (e.g. image missing)
            raise RunnerError(f"docker could not run the container: {output.strip()[:500]}")
        return RunResult(
            exit_code=None if timed_out else code,
            output=output,
            truncated=sink.get("truncated", False),
            timed_out=timed_out,
            result=None if timed_out else parse_result(output),
        )


def _host_env() -> dict:
    """The docker CLI gets only what it needs to reach the daemon; never app secrets."""
    keep = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "XDG_RUNTIME_DIR")
    return {k: os.environ[k] for k in keep if k in os.environ}


_override = None


def get_runner():
    """The configured runner; tests may install another with `set_runner`."""
    if _override is not None:
        return _override
    from django.conf import settings

    return DockerRunner(settings.EVALUATION_DOCKER, settings.EVALUATION_MAX_OUTPUT_BYTES)


def set_runner(runner) -> None:
    global _override
    _override = runner
