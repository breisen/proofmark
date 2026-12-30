"""A question put to the person in their client's own dialog (an MCP elicitation), however long what they must read is.

What is asked about is shown whole: a line too long for a dialog comes in numbered parts, and a listing too long for one
dialog in numbered pages, each a question of its own. Only a yes to every page counts. When what is asked about
changes while the person reads, earlier answers don't count: a newer client is asked again from the first page, an
older one's call ends with nothing recorded. The agent that calls the tool can't answer: the answers come from the
client, never from the tool's arguments.
"""
from __future__ import annotations

import inspect
import re
import unicodedata
from typing import Annotated, Any, Callable

from mcp.server.elicitation import AcceptedElicitation, CancelledElicitation, DeclinedElicitation
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.resolve import Elicit, Resolve
from pydantic import BaseModel, Field

MAX_LINE, MAX_MESSAGE, MAX_PAGES = 240, 6000, 10
PART = 200  # characters of a long line in each of its parts


class ReadPage(BaseModel):
    # strict: "yes" or 1 isn't an answer to this form
    read: bool = Field(strict=True, title="I have read this page: show the next",
                       description="No: stop, and nothing is recorded.")


def can_ask(ctx: Context | None) -> bool:
    """Did the client declare form elicitation (a bare `elicitation: {}` counts, as the SDK counts it)."""
    caps = ctx.client_capabilities if ctx is not None else None
    e = caps.elicitation if caps is not None else None
    return e is not None and (e.form is not None or e.url is None)


def plain(text: str) -> bool:
    """No control or invisible formatting character, which could draw a listing of its own."""
    return not any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in text)


def _lines(line: str) -> list[str]:
    """The line, or when it is too long to read in a dialog, the same text in numbered parts between bars, so that
    spaces at the end of one show. An escape such as \\u202e is never cut in two."""
    if len(line) <= MAX_LINE:
        return [line]
    parts = [""]
    for token in re.findall(r"\\u[0-9a-fA-F]{4}|\\.|.", line):
        if len(parts[-1]) + len(token) > PART:
            parts.append("")
        parts[-1] += token
    return [f"The next line is {len(line):,} characters long, in {len(parts)} parts, each between two bars:",
            *(f"  {i}/{len(parts)} |{p}|" for i, p in enumerate(parts, 1))]


def pages(title: str, mark: str, listing: list[str]) -> list[str] | None:
    """The messages that show the whole listing, or None when there would be more than MAX_PAGES. `title` says what is
    asked and `mark` (a hash of what is approved) ties every page to it."""
    lines = [x for line in listing for x in _lines(line)]
    room = MAX_MESSAGE - len(title) - len(mark) - 200
    found: list[list[str]] = [[]]
    for line in lines:
        if found[-1] and sum(len(x) + 1 for x in found[-1]) + len(line) > room:
            found.append([])
        found[-1].append(line)
    if len(found) == 1:
        return ["\n".join([title, "", *lines])]
    if len(found) > MAX_PAGES:
        return None
    return ["\n".join([f"Page {i} of {len(found)}. {title}",
                       f"{mark}. Nothing is recorded unless you say yes to every page.", "", *page])
            for i, page in enumerate(found, 1)]


_Outcome = AcceptedElicitation[BaseModel] | DeclinedElicitation | CancelledElicitation


def _yes(outcome: Any) -> bool:
    return isinstance(outcome, AcceptedElicitation) and isinstance(outcome.data, BaseModel) \
        and all(v is True for v in outcome.data.model_dump().values())


def question(snapshot: Callable[..., dict], last: type[BaseModel]) -> Callable[..., dict]:
    """A resolver that shows the person snapshot(...)["pages"], one after another, and returns {"yes": every page was
    answered yes, "how": what else was answered}. `last` is the form of the last page, a yes or no field. No pages is
    no question, and no yes."""
    # The SDK has one question per resolver and finds a resolver's dependencies in its annotations, so there is one for
    # each page there may be, each waiting for the one before it.
    def page(n: int, before: Callable[..., Any] | None) -> Callable[..., Any]:
        def ask(snap: dict, answer: Any = None) -> Any:
            if n >= len(snap["pages"]) or (n and not _yes(answer)):
                return None
            return Elicit(snap["pages"][n], last if n == len(snap["pages"]) - 1 else ReadPage)
        ask.__annotations__ = {"snap": Annotated[dict, Resolve(snapshot)]}
        if before is None:
            ask.__signature__ = inspect.Signature([inspect.Parameter("snap", inspect.Parameter.KEYWORD_ONLY)])
        else:
            ask.__annotations__["answer"] = Annotated[_Outcome, Resolve(before)]
        return ask

    asks: list[Callable[..., Any]] = []
    for n in range(MAX_PAGES):
        asks.append(page(n, asks[-1] if asks else None))

    def verdict(snap: dict, **answers: Any) -> dict:
        given = [answers[f"page{n}"] for n in range(len(snap["pages"]))]
        no = next((a for a in given if not _yes(a)), None)
        how = no.action if isinstance(no, (DeclinedElicitation, CancelledElicitation)) else "said no"
        return {"yes": bool(given) and no is None, "how": how}
    named = {f"page{n}": Annotated[_Outcome, Resolve(ask)] for n, ask in enumerate(asks)}
    verdict.__annotations__ = {"snap": Annotated[dict, Resolve(snapshot)], **named, "return": dict}
    verdict.__signature__ = inspect.Signature([inspect.Parameter(k, inspect.Parameter.KEYWORD_ONLY)
                                              for k in ("snap", *named)])
    return verdict
