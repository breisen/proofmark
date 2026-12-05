# Design review

Only for a project that sets `ui.paths`, and only for pages a change touches. The visual direction is settled in
`design.guide` (the shared shell, the tokens, the palette), when the project sets it; `design.notes` adds the
project's own checking tips. Use this to check a change against that direction, not to propose a new look.

## A quiet tool

The people using it are `design.audience`. They came to get something done, some of them in a hurry or on a
phone with large text. The interface should disappear into the task.
- One type family, the token scale, and the accent only for actions and selection.
- Motion only to show a change of state, short (about 150–250 ms), never decorative entrances. Reduced motion
  keeps the state change visible; it doesn't just switch animation off.
- Standard controls behave as people expect: no custom scrollbars or reinvented form controls.
- One vocabulary per kind of control across the app's main sections: the same "Save", the same delete
  confirmation, the same empty state.

## Minimum quality, on the rendered page

- Every state is designed: empty, loading, error, disabled, focus, and long or missing values.
- Text: lines about 65–75 characters at most, headings that wrap cleanly, body and placeholder contrast passing.
- Spacing comes from the tokens, not eyeballed. No card inside a card.
- Modals only when the task must be interrupted.
- Icons are icons, not text glyphs standing in for them.

**Defaults we reject** (they look generated, not designed): eyebrow labels above headings · all-caps labels
outside badges · 01/02 numbering on things that aren't a sequence · the same radius and soft shadow on every
card · a coloured bar down one side as decoration · gradient or glass effects · a highlighted single word in a
heading · "→" appended to links · strings of metadata separated by middle dots. Ask of any structural device:
does it carry information, or only decorate?

## Inconsistencies: classify, then fix at that level

1. **Missing token:** add or use the token (`design.token_test` holds the line, when the project sets it).
2. **One-off:** something that should use a shared component or the shell. Move it there.
3. **Flow mismatch:** this page does a task differently from its neighbours. Align it with them, or file it if
   it's bigger than the change.
4. **Local defect:** fix it in place.

Order of work: a blocked or broken task first, then missing states, then drift (1–3), then polish.

## Cognitive load (the grouping and navigation reviewer)

Walk the main task of each changed page as each person in `design.personas` (by default a first-time user,
someone on a phone with text at 200%, and a hurried expert). For text at 200%, enlarge the root font size and
check that the page's text really grows: text sized in px doesn't, and then the page fails this check until it
moves to relative units (`design.notes` may give the project's way round it). Page zoom is a separate check.

Flag more than four visible choices at one decision point, anything they must remember from one screen to the
next, and detail shown before it's needed (progressive disclosure). One or two problems: fine. Two or three:
address soon. Four or more: the page gates on it.

## Findings

Number findings F1, F2 and so on, one defect each (never bundled), with a priority and a fix:
- **P0, P1:** a blocked task, or an accessibility blocker. These gate.
- **P2, P3:** polish and drift. These go to the backlog (§6 step 5 of the workflow skill).

End with a **Keep** line naming what must not be lost while fixing, and the evidence line (what was rendered and
how, at which `ui.viewports` widths, and what wasn't tested). Touch: an emulated viewport proves layout, not
gestures. For a chart or a drag, check for mouse-only handlers, a missing `touch-action`, and drag state that isn't
cleared on cancel or blur.
