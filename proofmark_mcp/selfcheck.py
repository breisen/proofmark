"""Connect to the server the way an agent would and report what answers. bootstrap.py runs this with the project's
virtual environment; it prints one JSON object and exits 1 when any check fails.

  python -m proofmark_mcp.selfcheck [--http URL_BASE] [--stdio] [--dev]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


async def _tools(target) -> dict:
    try:
        async with Client(target) as c:
            names = sorted(t.name for t in (await c.list_tools()).tools)
            return {"ok": True, "protocol": c.protocol_version, "tools": len(names), "names": names}
    except BaseException as e:  # an ExceptionGroup from the transport carries the cause inside
        cause = e
        while isinstance(cause, BaseExceptionGroup) and cause.exceptions:
            cause = cause.exceptions[0]
        return {"ok": False, "error": f"{type(cause).__name__}: {cause}"[:300]}


async def run(http: str | None, stdio: bool, dev: bool) -> dict:
    out: dict = {}
    if http:
        base = http.rstrip("/")
        out["http /mcp"] = await _tools(f"{base}/mcp")
        if dev:
            out["http /mcp/dev"] = await _tools(f"{base}/mcp/dev")
    if stdio:
        for which in ("main", "dev") if dev else ("main",):
            params = StdioServerParameters(command=sys.executable, args=["-m", "proofmark_mcp", "--stdio", which],
                                           cwd=str(ROOT))
            out[f"stdio {which}"] = await _tools(params)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(prog="selfcheck")
    ap.add_argument("--http", help="base URL, e.g. http://127.0.0.1:8766")
    ap.add_argument("--stdio", action="store_true")
    ap.add_argument("--dev", action="store_true", help="check the dev endpoint too")
    a = ap.parse_args()
    res = asyncio.run(run(a.http, a.stdio, a.dev))
    print(json.dumps(res, indent=1))
    sys.exit(0 if res and all(v["ok"] for v in res.values()) else 1)


if __name__ == "__main__":
    main()
