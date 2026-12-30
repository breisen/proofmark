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
import inspect
import ipaddress
import os
import signal
import sys
import threading
import time
import typing
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Callable

import anyio
import anyio.to_thread
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.request_state import RequestStateSecurity
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import approve as ap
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

MAIN_INSTRUCTIONS = """proofmark's gates beside Superpowers' process; the proofmark:gates skill says when. At a
session's start: ci_status, then project_config. At verification before completion: verify, one call for
select_tests, revert_proof or test_first, and check_weakened (call those alone to look closer; revert_proofs proves a
batch's fixes at once), then check_coverage and self_check. For a second opinion: models, review_package, then
delegate_start with kind "review"; read delegate_status once you need the result; delegate_cancel stops it.
trust_project only when the user asks for the file to be trusted; approve_settings for a settings change they want. metrics_escaped logs a bug that got past review;
github_issues at finishing a branch; metrics_report when the owner asks. Pass `repo` to every repository tool. Only
delegate_start and check_coverage with update=True change the repository."""

DEV_INSTRUCTIONS = MAIN_INSTRUCTIONS + """

The development endpoint, for working on proofmark itself: it adds fixture_repo, run_script, plugin_check,
metrics_log and server_info. Project work connects to /mcp."""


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


def described(fn: Callable[..., Any]) -> str:
    """A tool's description: its docstring on one line. The SDK would send the docstring's indentation and line breaks
    as they are."""
    return " ".join((fn.__doc__ or "").split())


def add(server: MCPServer, fn: Callable[..., Any], annotations: ToolAnnotations) -> None:
    server.add_tool(fn, description=described(fn), annotations=annotations)


PROGRESS_SECONDS = 15.0  # how often a call that runs commands says it is alive; Claude Code gives up after 1800 silent


CALLS: set[t.Call] = set()  # those running now


def stop_on_sigterm() -> None:
    """End on SIGTERM as before, but stop the running calls' commands first: they are in process groups of their own,
    so they would run on. The calls get a few seconds to remove their worktrees."""
    def end() -> None:
        for call in list(CALLS):
            call.stop()
        limit = time.monotonic() + 3
        while CALLS and time.monotonic() < limit:
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    def told(*_: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # a second one ends the server at once
        threading.Thread(target=end, daemon=True).start()

    if os.name == "posix":
        signal.signal(signal.SIGTERM, told)


def runs_commands(fn: Callable[..., Any]) -> Callable[..., Any]:
    """A tool that runs the project's commands, for as long as they take: the same function, except that its client is
    sent progress while it works, and that its commands are stopped when the client gives the call up. The SDK runs a
    plain function in a thread it can't stop: the call was dropped and its tests ran on."""
    async def tool(ctx: Context, **kw: Any) -> Any:
        call = t.Call()
        outcome: dict[str, Any] = {}

        def work() -> None:
            t.CALL.set(call)  # in this thread's own copy of the context
            CALLS.add(call)
            try:
                outcome["result"] = fn(**kw)
            except t.CallStopped:
                outcome["error"] = t.ToolError("the call was given up, and its commands were stopped")
            except Exception as e:  # raised again below: the task group would wrap it
                outcome["error"] = e
            finally:
                CALLS.discard(call)

        async def report() -> None:
            start = time.monotonic()
            try:
                while True:
                    await anyio.sleep(PROGRESS_SECONDS)
                    try:
                        await ctx.report_progress(time.monotonic() - start, message=call.doing)
                    except Exception:  # weakened: progress is a courtesy; the call's own result still goes out
                        pass
            finally:
                # Cancelled: the client gave up, or work() has ended and there is nothing to stop. The thread is
                # waited for either way, so its worktree is gone before the call is.
                call.stop()

        async with anyio.create_task_group() as tg:
            tg.start_soon(report)
            await anyio.to_thread.run_sync(work)
            tg.cancel_scope.cancel()
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    sig = inspect.signature(fn)
    hints = typing.get_type_hints(fn, include_extras=True)
    params = [p.replace(annotation=hints[n]) for n, p in sig.parameters.items()]
    ctx = inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)
    tool.__signature__ = sig.replace(parameters=[*params, ctx], return_annotation=hints["return"])
    tool.__annotations__ = {**hints, "ctx": Context}
    tool.__name__, tool.__qualname__, tool.__doc__ = fn.__name__, fn.__qualname__, fn.__doc__
    return tool


def _register_workflow_tools(server: MCPServer) -> None:
    add(server, t.project_config, READ)
    add(server, t.review_package, WRITES_TMP)  # it writes its review file in the temp folder
    add(server, t.check_weakened, READ)
    add(server, t.select_tests, READ)
    add(server, runs_commands(t.revert_proof), WRITES_TMP)
    add(server, runs_commands(t.revert_proofs), WRITES_TMP)
    add(server, runs_commands(t.test_first), WRITES_TMP)
    add(server, runs_commands(t.verify), RUNS_PROJECT)
    add(server, t.check_coverage, RUNS_PROJECT)
    add(server, t.self_check, READ)
    add(server, t.metrics_escaped, WRITES_LOG)
    add(server, t.metrics_report, NETWORK)
    add(server, d.delegate_start, STARTS_AGENT)
    add(server, d.delegate_status, READS_JOB)
    add(server, d.delegate_cancel, KILLS_JOB)
    add(server, m.models, NETWORK)
    add(server, gh.github_issues, NETWORK)
    add(server, gh.ci_status, NETWORK)
    from . import trust as tr  # the person trusts a project's file in the client's dialog
    add(server, tr.trust_project, ASKS_USER)
    add(server, ap.approve_settings, ASKS_USER)


READING_SECONDS = 3600.0  # how long the person may take over one page of a dialog; the SDK's own limit is 10 minutes


def build_main_server() -> MCPServer:
    server = MCPServer(name="proofmark", title="proofmark workflow", version=version(),
                       instructions=MAIN_INSTRUCTIONS, website_url=homepage(),
                       request_state_security=RequestStateSecurity.ephemeral(ttl=READING_SECONDS))
    _register_workflow_tools(server)
    return server


def build_dev_server() -> MCPServer:
    server = MCPServer(name="proofmark-dev", title="proofmark workflow (development)", version=version(),
                       instructions=DEV_INSTRUCTIONS, website_url=homepage(),
                       request_state_security=RequestStateSecurity.ephemeral(ttl=READING_SECONDS))
    _register_workflow_tools(server)
    add(server, t.fixture_repo, WRITES_TMP)
    add(server, t.run_script, WRITES_LOG)
    add(server, t.plugin_check, READ)
    add(server, t.metrics_log, READ)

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

    add(server, server_info, READ)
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
        stop_on_sigterm()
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
