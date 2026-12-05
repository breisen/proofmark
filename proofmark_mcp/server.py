"""The proofmark workflow as an MCP server, on the official Python SDK (the `mcp` package, protocol 2026-07-28).

Two Streamable HTTP endpoints in one process:

  /mcp       for agents doing work in a project that has a .proofmark.toml (or none: then the defaults apply): the
             deterministic steps of the workflow as tools.
  /mcp/dev   the same tools plus ones for developing and testing this plugin: a fixture repository, raw script runs,
             the plugin's own checks, the metrics log and the server's own configuration.

One process serves many projects: every tool reads the .proofmark.toml of the repository its call names, never one
read at startup.

Run with `python -m proofmark_mcp` (see --help), or import build_app() into another ASGI host. Both endpoints are
stateless: a request carries everything, so a restart loses nothing and a client needs no session. With
`--stdio main` or `--stdio dev`, one endpoint's tools are served over stdio instead, for clients that launch the
server themselves. bootstrap.py at the project root wires either form into an agent.
"""
from __future__ import annotations

import argparse
import os
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import config as rc
from . import delegate as d
from . import github as gh
from . import models as m
from . import tools as t

MAIN_PATH = "/mcp"
DEV_PATH = "/mcp/dev"
DEFAULT_PORT = 8766  # PROOFMARK_MCP_PORT overrides it; not 8765, so it can run beside another MCP server on that one
HOMEPAGE_FALLBACK = "https://github.com/breisen/proofmark"

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITES_LOG = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
WRITES_TMP = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
NETWORK = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
# Creates a branch and worktree and runs an autonomous agent, which reaches outside this machine.
STARTS_AGENT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
READS_JOB = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False)
KILLS_JOB = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)

MAIN_INSTRUCTIONS = """Deterministic steps of the proofmark workflow (the proofmark:workflow skill). Use these
instead of doing the step by hand. project_config first: the project's .proofmark.toml as the tools read it (its firm
rules, test commands, which optional features are on, and any problems in the file). Then review_package (§6 step 1,
with risk lines), check_weakened (§4, before any combine or merge), select_tests (§4, which test files a diff touches),
revert_proof (§4, in a temporary worktree), self_check (§3, a line per self-check class the project enables),
verify_report (Reports: an agent's report against git), metrics_round / metrics_escaped / metrics_report / metrics_next
(Measuring and §6 step 8). When the project sets delegate.enabled, delegate_start hands a lean brief to a second agent
CLI (Antigravity's agy) in a new worktree and branch, to make a change or to review one; poll delegate_status for its
report, checked against git; delegate_cancel stops it. models says which model takes which job (models.json's roles).
github_issues lists the issues a branch or pull request will close (set against its milestone when the project sets
github.milestones), and after the merge gives the commands that close the rest (it reads GitHub and changes nothing).
Every repository tool takes `repo`, the checkout or worktree to work in; without it $PROOFMARK_REPO is used. Each call
reads that repository's .proofmark.toml; without one the defaults apply and the result says so under "config". Only
delegate_start changes the repository (a new branch and worktree); otherwise only the metrics log and the models
cache are written."""

DEV_INSTRUCTIONS = MAIN_INSTRUCTIONS + """

This is the development endpoint. It adds: fixture_repo (a throwaway repository with a base and head commit to run the
other tools against), run_script (the plugin's scripts raw), plugin_check (the plugin's own checks before a commit),
metrics_log (the raw log) and server_info (this server and the configuration it sees). Agents doing project work
connect to /mcp, not here."""


def homepage() -> str:
    """The plugin's home, from plugin.json, so it is set in one place."""
    try:
        p = t.manifests()["plugin"]
    except (OSError, ValueError):
        return HOMEPAGE_FALLBACK
    return str(p.get("homepage") or p.get("repository") or HOMEPAGE_FALLBACK)


def transcripts_globs(repo: str | None) -> list[str]:
    """The globs of the Claude Code folders the metrics script reads for this project: the same function it uses
    (proofmark_config.transcript_globs), so $PROOFMARK_TRANSCRIPTS is split on os.pathsep and $CLAUDE_CONFIG_DIR and the
    main worktree count. Without a repository, only $PROOFMARK_TRANSCRIPTS's globs."""
    if repo:
        return rc.transcript_globs(rc.load(repo))
    env = os.environ.get("PROOFMARK_TRANSCRIPTS", "").strip()
    return [os.path.expanduser(g.strip()) for g in env.split(os.pathsep) if g.strip()]


def version() -> str:
    try:
        return str(t.manifests()["plugin"].get("version", ""))
    except (OSError, ValueError):
        return ""


def _register_workflow_tools(server: MCPServer) -> None:
    server.tool(annotations=READ)(t.project_config)
    server.tool(annotations=READ)(t.review_package)
    server.tool(annotations=READ)(t.check_weakened)
    server.tool(annotations=READ)(t.select_tests)
    server.tool(annotations=WRITES_TMP)(t.revert_proof)
    server.tool(annotations=READ)(t.self_check)
    server.tool(annotations=READ)(t.verify_report)
    server.tool(annotations=WRITES_LOG)(t.metrics_round)
    server.tool(annotations=WRITES_LOG)(t.metrics_escaped)
    server.tool(annotations=NETWORK)(t.metrics_report)
    server.tool(annotations=READ)(t.metrics_next)
    server.tool(annotations=STARTS_AGENT)(d.delegate_start)
    server.tool(annotations=READS_JOB)(d.delegate_status)
    server.tool(annotations=KILLS_JOB)(d.delegate_cancel)
    server.tool(annotations=NETWORK)(m.models)
    server.tool(annotations=NETWORK)(gh.github_issues)


def build_main_server() -> MCPServer:
    server = MCPServer(name="proofmark", title="proofmark workflow", version=version(),
                       instructions=MAIN_INSTRUCTIONS, website_url=homepage())
    _register_workflow_tools(server)
    return server


def build_dev_server() -> MCPServer:
    server = MCPServer(name="proofmark-dev", title="proofmark workflow (development)", version=version(),
                       instructions=DEV_INSTRUCTIONS, website_url=homepage())
    _register_workflow_tools(server)
    server.tool(annotations=WRITES_TMP)(t.fixture_repo)
    server.tool(annotations=WRITES_LOG)(t.run_script)
    server.tool(annotations=READ)(t.plugin_check)
    server.tool(annotations=READ)(t.metrics_log)

    @server.tool(annotations=READ)
    async def server_info() -> dict[str, Any]:
        """This server: version, endpoints, the tools on each, and the configuration it sees: the default repository
        ($PROOFMARK_REPO) and its .proofmark.toml (source, notes, problems), the metrics log, the transcripts glob and how
        many project folders it matches, whether sh and gh are on PATH. project_config shows any project's settings."""
        import glob
        import importlib.metadata as md
        import shutil
        import sys
        main_tools = sorted(x.name for x in await build_main_server().list_tools())
        dev_tools = sorted(x.name for x in await server.list_tools())
        repo = os.environ.get("PROOFMARK_REPO")
        project: dict[str, Any] | None = None
        if repo:
            try:
                s = t.project_config(repo)
                project = {k: s[k] for k in ("root", "source", "notes", "problems", "derived", "env_overrides")}
                project["name"] = s["values"]["project"]["name"]
            except t.ToolError as e:
                project = {"error": str(e)}
        globs = transcripts_globs(repo)
        try:
            agy = " ".join(d.find_agy())
        except t.ToolError as e:
            agy = f"none: {e}"
        return {
            "name": "proofmark", "version": version(), "mcp_sdk": md.version("mcp"),
            "python": sys.version.split()[0], "protocol_note": "streamable HTTP, stateless",
            "endpoints": {MAIN_PATH: main_tools, DEV_PATH: dev_tools},
            "dev_only": sorted(set(dev_tools) - set(main_tools)),
            "config": {
                "PROOFMARK_REPO": repo, "repo_is_git": bool(repo) and os.path.exists(os.path.join(repo, ".git")),
                "project": project,
                "PROOFMARK_METRICS_LOG": t.metrics_log_path(), "metrics_log_exists": os.path.exists(t.metrics_log_path()),
                "transcripts": globs, "transcript_folders": sum(len(glob.glob(g)) for g in globs),
                "sh": shutil.which("sh"), "gh": shutil.which("gh"),
                "PROOFMARK_DELEGATE_DIR": str(d.jobs_dir()), "agy": agy,
            },
        }

    return server


def build_app(host: str = "127.0.0.1", json_response: bool = True) -> Starlette:
    """One Starlette app with the two endpoints. Stateless: no session ids, so any request can go to any process."""
    security = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        # The SDK protects loopback hosts on its own; elsewhere, accept any Host (put a reverse proxy in front).
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    main, dev = build_main_server(), build_dev_server()
    kw = dict(stateless_http=True, json_response=json_response, transport_security=security, host=host)
    main_app = main.streamable_http_app(streamable_http_path=MAIN_PATH, **kw)
    dev_app = dev.streamable_http_app(streamable_http_path=DEV_PATH, **kw)

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "name": "proofmark", "version": version(), "endpoints": [MAIN_PATH, DEV_PATH]})

    @asynccontextmanager
    async def lifespan(_: Starlette):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(main.session_manager.run())
            await stack.enter_async_context(dev.session_manager.run())
            yield

    routes = [r for r in dev_app.routes] + [r for r in main_app.routes] + [Route("/health", health, methods=["GET"])]
    return Starlette(routes=routes, lifespan=lifespan)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="proofmark-mcp", description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=os.environ.get("PROOFMARK_MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PROOFMARK_MCP_PORT", DEFAULT_PORT)))
    ap.add_argument("--repo", help="the project checkout tools use when a call gives no repo (sets PROOFMARK_REPO)")
    ap.add_argument("--log-level", default="info")
    ap.add_argument("--stdio", choices=("main", "dev"),
                    help="serve one endpoint's tools over stdin and stdout instead of HTTP, for clients that start the "
                         "server themselves (main = the /mcp tools, dev = the /mcp/dev tools)")
    a = ap.parse_args(argv)
    if a.repo:
        os.environ["PROOFMARK_REPO"] = a.repo
    if a.stdio:
        # Nothing may be printed to stdout here: it carries the protocol.
        (build_dev_server() if a.stdio == "dev" else build_main_server()).run("stdio")
        return
    import uvicorn
    print(f"proofmark {version()}: http://{a.host}:{a.port}{MAIN_PATH} (agents) and "
          f"http://{a.host}:{a.port}{DEV_PATH} (development)", flush=True)
    uvicorn.run(build_app(host=a.host), host=a.host, port=a.port, log_level=a.log_level)


if __name__ == "__main__":
    main()
