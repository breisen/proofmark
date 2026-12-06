"""The parameters many tools share, each with the short description a client shows in the tool's input schema.

A tool's own parameters carry theirs inline (`Annotated[..., Field(description=...)]`). Annotated leaves a plain
Python call unchanged: the defaults are the function's own.
"""
from __future__ import annotations

from typing import Annotated

from pydantic import Field

Repo = Annotated[str | None, Field(description="the checkout or worktree to work in; default $PROOFMARK_REPO")]
Base = Annotated[str, Field(description="the commit the change starts from, usually the branch point")]
Head = Annotated[str, Field(description="the commit the change ends at")]
Timeout = Annotated[int, Field(description="seconds each command run may take")]
TestCommand = Annotated[str, Field(description="the shell command that runs the test, as tests.run_one forms it")]
FixCommits = Annotated[list[str] | None, Field(
    description="one fix's commits in base..head, to prove that fix alone when tasks' tests and fixes interleave")]
