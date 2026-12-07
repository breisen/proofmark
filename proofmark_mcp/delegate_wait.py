"""Wait for a delegated job to end, then print one line: delegate_start's `watch` command.

The lead runs it as a background command, so its harness tells the lead when the job ends; nothing polls
delegate_status in the lead's context. Usage: python -m proofmark_mcp.delegate_wait <job dir> <job id> <seconds>.
It gives up after <seconds> (the job's timeout plus a margin) and says so. Standard library and delegate.py only.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from .delegate import job_state

INTERVAL = 10  # seconds between looks at the job's folder


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not argv[2].isdigit():
        print("usage: python -m proofmark_mcp.delegate_wait <job dir> <job id> <seconds>", file=sys.stderr)
        return 2
    d, job, deadline = Path(argv[0]), argv[1], time.time() + int(argv[2])
    state = "running"
    while time.time() < deadline:
        state = job_state(d)[0]
        if state != "running":
            break
        time.sleep(INTERVAL)
    if state == "running":
        print(f"delegate job {job} is still running after the wait: read delegate_status(job={job!r})")
    else:
        print(f"delegate job {job} ended ({state}): read delegate_status(job={job!r}) for the result")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
