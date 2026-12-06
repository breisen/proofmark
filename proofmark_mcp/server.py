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

Over HTTP: binding any address but loopback needs $PROOFMARK_MCP_TOKEN, and with a token set (on any address) every
request must carry `Authorization: Bearer <token>`. DNS-rebinding protection (the Host and Origin checks) is on for
every address; $PROOFMARK_MCP_ALLOWED_HOSTS, a comma list, adds hosts (`name` or `name:port`) and origins (with a
scheme, `https://name`). It is never turned off.
"""
from __future__ import annotations

import argparse
import hmac
import ipaddress
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import config as rc
from . import delegate as d
from . import github as gh
from . import models as m
from . import tools as t

MAIN_PATH = "/mcp"
DEV_PATH = "/mcp/dev"
DEFAULT_PORT = 8766  # PROOFMARK_MCP_PORT overrides it; not 8765, so it can run beside another MCP server on that one
HOMEPAGE_FALLBACK = "https://github.com/breisen/proofmark"
TOKEN_ENV = "PROOFMARK_MCP_TOKEN"
ALLOWED_HOSTS_ENV = "PROOFMARK_MCP_ALLOWED_HOSTS"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITES_LOG = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
WRITES_TMP = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
NETWORK = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
# Creates a branch and worktree and runs an autonomous agent, which reaches outside this machine.
STARTS_AGENT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
READS_JOB = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False)
# Runs the project's own command in the checkout, and with update=True writes the coverage baseline file.
RUNS_PROJECT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
KILLS_JOB = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
# Records a .proofmark.toml in the trust store, only when the person says yes in the client's dialog.
ASKS_USER = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

MAIN_INSTRUCTIONS = """proofmark's gates, beside Superpowers' process (the proofmark:gates skill says when to call
each). project_config first: the project's .proofmark.toml as the tools read it (its firm rules, test commands,
optional features, trust, and any problems in the file). At verification before completion, verify runs the gates
in one call (select_tests and its tests, revert_proof or test_first, check_weakened) with a one-line verdict; each
is also a tool of its own: select_tests (which test
files a diff touches, and the command to run them), revert_proof (a fix's test fails with the fix reverted, in a
temporary worktree; fix_commits picks one fix among interleaved commits), revert_proofs (several at once, in parallel), test_first (a feature's test was committed alone first and fails there, passes at head),
check_weakened (nothing quietly weakened), check_coverage (the coverage ratchet, when the project sets
coverage.command), self_check (a line per self-check class the project enables). For a second opinion from another
model family: models (which model takes which job, from models.json's roles), review_package (the review file for a
range), and, when the project sets delegate.enabled, delegate_start with kind "review" on Antigravity's agy; read
delegate_status when its result is needed (never poll it in a loop); delegate_cancel stops it. trust_project asks
the user, in the client's own dialog, to trust the project's .proofmark.toml (only they can answer); use it only when
they ask for the file to be trusted. metrics_report (cost
and quality per agent, period or change) and metrics_escaped (log a bug that got past review). ci_status, at a session's start, names
failed scheduled CI runs on the default branch. github_issues lists
the issues a branch or pull request will close, and after the merge the commands that close the rest (it reads GitHub
and changes nothing).
Every repository tool takes `repo`, the checkout or worktree to work in; without it $PROOFMARK_REPO is used. Each call
reads that repository's .proofmark.toml; without one the defaults apply and the result says so under "config". Only
delegate_start changes the repository (a new branch and worktree), and check_coverage with update=True raises the
committed coverage baseline; otherwise only the metrics log, the models cache, review_package's file in the system
temp folder, and the trust store when the user says yes to trust_project are written."""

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
    server.tool(annotations=WRITES_TMP)(t.review_package)  # it writes its review file in the temp folder
    server.tool(annotations=READ)(t.check_weakened)
    server.tool(annotations=READ)(t.select_tests)
    server.tool(annotations=WRITES_TMP)(t.revert_proof)
    server.tool(annotations=WRITES_TMP)(t.revert_proofs)
    server.tool(annotations=WRITES_TMP)(t.test_first)
    server.tool(annotations=RUNS_PROJECT)(t.verify)
    server.tool(annotations=RUNS_PROJECT)(t.check_coverage)
    server.tool(annotations=READ)(t.self_check)
    server.tool(annotations=WRITES_LOG)(t.metrics_escaped)
    server.tool(annotations=NETWORK)(t.metrics_report)
    server.tool(annotations=STARTS_AGENT)(d.delegate_start)
    server.tool(annotations=READS_JOB)(d.delegate_status)
    server.tool(annotations=KILLS_JOB)(d.delegate_cancel)
    server.tool(annotations=NETWORK)(m.models)
    server.tool(annotations=NETWORK)(gh.github_issues)
    server.tool(annotations=NETWORK)(gh.ci_status)
    from . import trust as tr  # the person trusts a project's file in the client's dialog
    server.tool(annotations=ASKS_USER)(tr.trust_project)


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


def is_loopback(host: str) -> bool:
    """Whether binding host listens on this machine only."""
    h = host.strip().strip("[]")
    if h.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _split_list(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def security_settings(host: str, extra: list[str] | None = None) -> TransportSecuritySettings:
    """The Host and Origin checks, on for every bind address. Allowed: the loopback names and the bound address (each
    on any port), and each of `extra`: a bare `name` or `name:port` is a Host (any port when it has none) and the
    http and https origins of that name; an entry with a scheme (`https://name`) is an origin only. Browsers send an
    Origin; agents don't, so a request without one passes the origin check."""
    hosts: list[str] = []
    origins: list[str] = []

    def add_host(h: str) -> None:
        if h.count(":") > 1 and not h.startswith("["):  # a bare IPv6 address
            h = f"[{h}]"
        has_port = ":" in (h.rsplit("]", 1)[-1] if h.startswith("[") else h)
        hosts.append(h)
        if not has_port:
            hosts.append(f"{h}:*")
        for scheme in ("http", "https"):
            origins.append(f"{scheme}://{h}")
            if not has_port:
                origins.append(f"{scheme}://{h}:*")

    for h in LOOPBACK_HOSTS:
        hosts += [h, f"{h}:*"]
    bound = host.strip()
    if bound and bound not in ("0.0.0.0", "::", "[::]") and not is_loopback(bound):
        add_host(bound)
    for x in extra or []:
        if "://" in x:
            origins.append(x.rstrip("/"))
        else:
            add_host(x)
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=list(dict.fromkeys(hosts)),
                                     allowed_origins=list(dict.fromkeys(origins)))


class BearerAuth:
    """Every HTTP request must carry `Authorization: Bearer <token>`; others get 401. Lifespan events pass."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            got = b""
            for k, v in scope.get("headers", []):
                if k.lower() == b"authorization":
                    got = v
                    break
            scheme, _, cred = got.partition(b" ")
            if scheme.lower() != b"bearer" or not hmac.compare_digest(cred.strip(), self.token):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                resp = Response("Unauthorized: send Authorization: Bearer <PROOFMARK_MCP_TOKEN>", status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="proofmark"'})
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(host: str = "127.0.0.1", json_response: bool = True, token: str | None = None,
              allowed_hosts: list[str] | None = None) -> Starlette:
    """One Starlette app with the two endpoints. Stateless: no session ids, so any request can go to any process.

    token defaults to $PROOFMARK_MCP_TOKEN and allowed_hosts to $PROOFMARK_MCP_ALLOWED_HOSTS. Raises ValueError for
    a host other than loopback without a token: nothing would stop anyone who can reach the port from running the
    tools."""
    if token is None:
        token = os.environ.get(TOKEN_ENV, "")
    token = token.strip()
    if allowed_hosts is None:
        allowed_hosts = _split_list(os.environ.get(ALLOWED_HOSTS_ENV))
    if not token and not is_loopback(host):
        raise ValueError(f"refusing to serve on {host} without a token: anyone who reaches it could run the tools. "
                         f"Set {TOKEN_ENV} to a long random secret (clients then send `Authorization: Bearer "
                         f"<token>`), or bind 127.0.0.1")
    security = security_settings(host, allowed_hosts)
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
    middleware = [Middleware(BearerAuth, token=token)] if token else []
    return Starlette(routes=routes, lifespan=lifespan, middleware=middleware)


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
    try:
        app = build_app(host=a.host)
    except ValueError as e:
        print(f"proofmark-mcp: {e}", file=sys.stderr, flush=True)
        sys.exit(2)
    print(f"proofmark {version()}: http://{a.host}:{a.port}{MAIN_PATH} (agents) and "
          f"http://{a.host}:{a.port}{DEV_PATH} (development)", flush=True)
    uvicorn.run(app, host=a.host, port=a.port, log_level=a.log_level)


if __name__ == "__main__":
    main()
